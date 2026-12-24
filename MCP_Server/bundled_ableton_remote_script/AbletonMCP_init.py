# AbletonMCP/init.py
from __future__ import absolute_import, print_function, unicode_literals

from _Framework.ControlSurface import ControlSurface
import os
import math
import select
import socket
import json
import threading
import time
import traceback

# Change queue import for Python 2
try:
    import Queue as queue  # Python 2
except ImportError:
    import queue  # Python 3

# Constants for socket communication
DEFAULT_PORT = 9877
# Loopback, not 0.0.0.0. This socket takes unauthenticated commands that import
# arbitrary absolute paths, load browser items and drive the transport, so
# anything that can reach the port controls the DAW. Binding every interface
# exposed that to the whole local network, and to any network the machine is
# routable from.
#
# Running Live and the MCP server on different machines is the one legitimate
# reason to widen this; set ABLETON_MCP_HOST to do so deliberately, and put it
# behind a trusted network or an explicit relay.
HOST = os.environ.get("ABLETON_MCP_HOST", "127.0.0.1")

# A command that never completes must not grow the buffer without bound.
# Generous enough for a large add_notes_to_clip payload.
MAX_REQUEST_BYTES = 16 * 1024 * 1024

# Bumped whenever the TCP command surface changes; the MCP server compares
# this to EXPECTED_REMOTE_SCRIPT_VERSION.
SCRIPT_VERSION = "1.11.2"
PROTOCOL_VERSION = 1

SCRIPT_CAPABILITIES = [
    "get_script_info",
    "get_session_info",
    "get_track_info",
    "create_midi_track",
    "create_audio_track",
    "set_track_name",
    "create_clip",
    "create_audio_clip",
    "add_notes_to_clip",
    "clear_notes_from_clip",
    "set_clip_name",
    "set_arrangement_clip_name",
    "set_tempo",
    "fire_clip",
    "stop_clip",
    "delete_clip",
    "start_playback",
    "stop_playback",
    "load_instrument_or_effect",
    "load_browser_item",
    "switch_to_arrangement_view",
    "set_current_song_time",
    "duplicate_session_clip_to_arrangement",
    "map_rack_magnitude",
    "inspect_rack",
    "get_browser_item",
    "get_browser_categories",
    "get_browser_items",
    "get_browser_tree",
    "get_browser_items_at_path",
    "get_arrangement_clips",
    "get_clip_notes",
    "get_device_parameters",
    "get_session_snapshot",
    "drain_passive_events",
    "set_device_parameter",
    "get_mixer",
    "set_track_volume",
    "set_track_panning",
    "set_send",
    "set_track_mute",
    "set_track_solo",
    "get_drum_pads",
    "get_nested_device_parameters",
    "set_nested_device_parameter",
    "delete_track",
    "delete_return_track",
    "delete_device",
    "delete_nested_device",
    "create_return_track",
    "get_clip_automation",
    "write_clip_automation",
    "clear_clip_automation",
    "fill_arrangement",
    "fill_arrangement_section",
    "set_arrangement_loop",
    "get_arrangement_layout",
    "get_locators",
    "toggle_cue_at_playhead",
    "rename_locator",
    "modify_notes",
    "delete_notes",
    "get_groove_pool",
    "load_groove",
    "assign_groove",
    "set_groove_amount",
    "set_groove_params",
    "get_meters",
    "search_browser",
    "clear_clip_groove",
]

# New parameters on existing commands. Older scripts silently ignore unknown
# params, which for these would hit the wrong target, so the server checks
# for the feature before sending them.
SCRIPT_FEATURES = [
    # delete_clip accepts view="arrangement" (else: deletes the Session clip in that slot)
    "delete_arrangement_clip",
    # load_browser_item accepts track_type return/master (else: loads onto regular track N)
    "load_on_return_or_master",
    # get/set_device_parameter accept track_type and parameter_name (else: track N, index 0)
    "device_params_anywhere",
]

# Queue bounds limit the work accepted and executed during one Live callback.
MAX_PENDING_COMMANDS = 64
MAX_COMMANDS_PER_TICK = 8
COMMAND_TIMEOUT = 10.0
LONG_COMMAND_TIMEOUT = 60.0
_command_clock = getattr(time, "monotonic", time.time)


class _CommandRequest(object):
    def __init__(self, command, deadline, client=None):
        self.client = client
        self.command = command
        self.deadline = deadline
        self.completed = threading.Event()
        self._lock = threading.Lock()
        self._state = "pending"
        self.response = None

    def begin(self):
        with self._lock:
            if self._state != "pending":
                return False
            if _command_clock() >= self.deadline:
                self._cancel("Timeout waiting for operation to complete")
                return False
            self._state = "running"
            return True

    def complete(self, response):
        with self._lock:
            if self._state == "running":
                self._state = "complete"
                self.response = response
                self.completed.set()

    def _cancel(self, message):
        if self._state in ("complete", "cancelled"):
            return
        if self._state == "running":
            message += "; operation started, outcome unknown; do not automatically retry"
        else:
            message += "; command not executed"
        self._state = "cancelled"
        self.response = {"status": "error", "message": message}
        self.completed.set()

    def cancel(self, message):
        with self._lock:
            self._cancel(message)


def create_instance(c_instance):
    """Create and return the AbletonMCP script instance"""
    return AbletonMCP(c_instance)

class AbletonMCP(ControlSurface):
    """AbletonMCP Remote Script for Ableton Live"""
    
    def __init__(self, c_instance):
        """Initialize the control surface"""
        ControlSurface.__init__(self, c_instance)
        self.log_message(
            "AbletonMCP Remote Script initializing... (script v%s)"
            % SCRIPT_VERSION
        )
        
        # Socket server for communication
        self.server = None
        self.client_threads = []
        self.server_thread = None
        self.running = False
        
        # Cache the song reference for easier access
        self._song = self.song()

        # Passive human-UI event queue (drained by MCP → Supabase)
        self._passive_events = []
        self._passive_lock = threading.Lock()
        self._passive_max = 500
        self._passive_track_count = None
        self._passive_track_bindings = []  # (track, [(add_name, callback), ...]) for cleanup
        self._song_passive_callbacks = []
        
        self._initialize_command_dispatch()

        # Start the socket server
        self.start_server()

        # Register LOM listeners for passive capture (after song is ready)
        try:
            self._setup_passive_listeners()
        except Exception as e:
            self.log_message("Passive listener setup failed: " + str(e))
            self.log_message(traceback.format_exc())
        
        self.log_message("AbletonMCP initialized")
        
        # Show a message in Ableton
        self.show_message("AbletonMCP: Listening for commands on port " + str(DEFAULT_PORT))
    
    def disconnect(self):
        """Called when Ableton closes or the control surface is removed"""
        self.log_message("AbletonMCP disconnecting...")
        self.running = False
        self._shutdown_commands()

        try:
            self._teardown_passive_listeners()
        except Exception as e:
            self.log_message("Passive listener teardown error: " + str(e))
        
        # Stop the server
        if self.server:
            try:
                self.server.close()
            except:
                pass
        
        # Wait for the server thread to exit
        if self.server_thread and self.server_thread.is_alive():
            self.server_thread.join(1.0)
            
        # Clean up any client threads
        for client_thread in self.client_threads[:]:
            if client_thread.is_alive():
                # We don't join them as they might be stuck
                self.log_message("Client thread still alive during disconnect")
        
        ControlSurface.disconnect(self)
        self.log_message("AbletonMCP disconnected")
    
    def start_server(self):
        """Start the socket server in a separate thread"""
        try:
            self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.server.bind((HOST, DEFAULT_PORT))
            self.server.listen(5)  # Allow up to 5 pending connections
            
            self.running = True
            self.server_thread = threading.Thread(target=self._server_thread)
            self.server_thread.daemon = True
            self.server_thread.start()
            
            self.log_message("Server started on port " + str(DEFAULT_PORT))
        except Exception as e:
            self.log_message("Error starting server: " + str(e))
            self.show_message("AbletonMCP: Error starting server - " + str(e))
    
    def _server_thread(self):
        """Server thread implementation - handles client connections"""
        try:
            self.log_message("Server thread started")
            # Set a timeout to allow regular checking of running flag
            self.server.settimeout(1.0)
            
            while self.running:
                try:
                    # Accept connections with timeout
                    client, address = self.server.accept()
                    self.log_message("Connection accepted from " + str(address))
                    
                    with self._command_lock:
                        if self._command_stopped:
                            client.close()
                            break
                        self._clients.add(client)

                    # Handle client in a separate thread
                    client_thread = threading.Thread(
                        target=self._handle_client,
                        args=(client,)
                    )
                    client_thread.daemon = True
                    client_thread.start()
                    
                    # Keep track of client threads
                    self.client_threads.append(client_thread)
                    
                    # Clean up finished client threads
                    self.client_threads = [t for t in self.client_threads if t.is_alive()]
                    
                except socket.timeout:
                    # No connection yet, just continue
                    continue
                except Exception as e:
                    if self.running:  # Only log if still running
                        self.log_message("Server accept error: " + str(e))
                    time.sleep(0.5)
            
            self.log_message("Server thread stopped")
        except Exception as e:
            self.log_message("Server thread error: " + str(e))
    
    def _handle_client(self, client):
        """Handle communication with a connected client"""
        self.log_message("Client handler started")
        client.settimeout(None)  # No timeout for client socket
        # Accumulate raw bytes, never per-chunk text. A multi-byte UTF-8
        # character (an accented clip name, an emoji) can straddle two recv()
        # boundaries; decoding each chunk on its own raises there, and the old
        # code answered that with an error frame pushed into a stream the
        # client was still reading a real response from, desynchronising the
        # connection for good.
        buffer = b''

        try:
            while self.running:
                try:
                    # Receive data
                    data = client.recv(8192)

                    if not data:
                        # Client disconnected
                        self.log_message("Client disconnected")
                        break

                    buffer += data

                    if len(buffer) > MAX_REQUEST_BYTES:
                        buffer = b''
                        raise ValueError(
                            "Request exceeded %d bytes without a complete JSON command"
                            % MAX_REQUEST_BYTES)

                    try:
                        # Only a fully received command decodes and parses.
                        # Either error means "not all here yet", so wait.
                        command = json.loads(buffer.decode('utf-8'))
                    except (ValueError, UnicodeDecodeError):
                        continue

                    buffer = b''  # Clear buffer after successful parse

                    self.log_message("Received command: " + str(command.get("type", "unknown")))

                    # Process the command and get response
                    response = self._process_command(command, client=client)

                    # Send the response with explicit encoding
                    client.sendall(json.dumps(response).encode('utf-8'))

                except Exception as e:
                    self.log_message("Error handling client data: " + str(e))
                    self.log_message(traceback.format_exc())

                    # Every error that reaches here leaves the request/response
                    # stream in an unknown state, so report it and close rather
                    # than carry on out of step with the client.
                    error_response = {
                        "status": "error",
                        "message": str(e)
                    }
                    try:
                        client.sendall(json.dumps(error_response).encode('utf-8'))
                    except Exception:
                        pass
                    break
        except Exception as e:
            self.log_message("Error in client handler: " + str(e))
        finally:
            with self._command_lock:
                self._clients.discard(client)
            try:
                client.close()
            except:
                pass
            self.log_message("Client handler stopped")
    
    def _initialize_command_dispatch(self):
        """Called during Live's main-thread control-surface construction."""
        self._command_thread = threading.current_thread().ident
        self._command_queue = queue.Queue(maxsize=MAX_PENDING_COMMANDS)
        self._command_lock = threading.Lock()
        self._command_requests = set()
        self._command_stopped = False
        self._clients = set()

    def update_display(self):
        """Live calls this on its main thread; socket workers only enqueue."""
        ControlSurface.update_display(self)
        self._drain_commands()

    def _drain_commands(self):
        if threading.current_thread().ident != self._command_thread:
            raise RuntimeError("Command queue must be drained on Live's main thread")
        for _ in range(MAX_COMMANDS_PER_TICK):
            try:
                request = self._command_queue.get_nowait()
            except queue.Empty:
                break
            # Check EOF here too: the worker may still be sleeping after its
            # previous connection check. Peeking never consumes command bytes.
            if self._client_disconnected(request.client):
                request.cancel("Client disconnected")
            # Deadline and cancellation are checked atomically before execution.
            elif request.begin():
                request.complete(self._execute_command(request.command))

    def _shutdown_commands(self):
        with self._command_lock:
            self._command_stopped = True
            for request in self._command_requests:
                request.cancel("Remote Script disconnected")
            clients = list(self._clients)
        # Wake workers blocked in recv(), without joining them on Live's thread.
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except (OSError, AttributeError):
                pass
            try:
                client.close()
            except OSError:
                pass

    def _client_disconnected(self, client):
        if client is None:
            return False
        try:
            readable, _, _ = select.select([client], [], [], 0)
            return bool(readable) and not client.recv(1, socket.MSG_PEEK)
        except (OSError, ValueError):
            return True

    def _process_command(self, command, client=None):
        """Wait on a bounded main-thread handoff, never execute on a worker."""
        if threading.current_thread().ident == self._command_thread:
            return {"status": "error", "message": "Command handoff requires a socket worker"}
        timeout = LONG_COMMAND_TIMEOUT if command.get("type") == "create_audio_clip" else COMMAND_TIMEOUT
        request = _CommandRequest(command, _command_clock() + timeout, client)
        with self._command_lock:
            if self._command_stopped:
                return {"status": "error", "message": "Remote Script disconnected"}
            try:
                self._command_queue.put_nowait(request)
            except queue.Full:
                return {"status": "error", "message": "Main-thread command queue is full; command not executed"}
            self._command_requests.add(request)
        try:
            while not request.completed.is_set():
                if self._client_disconnected(client):
                    request.cancel("Client disconnected")
                    break
                remaining = request.deadline - _command_clock()
                if remaining <= 0:
                    request.cancel("Timeout waiting for operation to complete")
                    break
                request.completed.wait(min(0.05, remaining))
            return request.response
        finally:
            with self._command_lock:
                self._command_requests.discard(request)

    def _execute_command(self, command):
        """Process a command from the client and return a response"""
        command_type = command.get("type", "")
        params = command.get("params", {})
        
        # Initialize response
        response = {
            "status": "success",
            "result": {}
        }
        
        try:
            # Route the command to the appropriate handler
            if command_type == "get_script_info":
                response["result"] = self._get_script_info()
            elif command_type == "get_session_info":
                response["result"] = self._get_session_info()
            elif command_type == "get_track_info":
                track_index = params.get("track_index", 0)
                response["result"] = self._get_track_info(track_index)
            elif command_type == "get_mixer":
                response["result"] = self._get_mixer(
                    params.get("track_index", 0), params.get("track_type", "track"))
            elif command_type == "create_midi_track":
                index = params.get("index", -1)
                response["result"] = self._create_midi_track(index)
            elif command_type == "create_audio_track":
                index = params.get("index", -1)
                response["result"] = self._create_audio_track(index)
            elif command_type == "set_track_name":
                track_index = params.get("track_index", 0)
                name = params.get("name", "")
                response["result"] = self._set_track_name(track_index, name)
            elif command_type == "create_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                length = params.get("length", 4.0)
                response["result"] = self._create_clip(track_index, clip_index, length)
            elif command_type == "create_audio_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                path = params.get("path", "")
                response["result"] = self._create_audio_clip(track_index, clip_index, path)
            elif command_type == "add_notes_to_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                notes = params.get("notes", [])
                response["result"] = self._add_notes_to_clip(track_index, clip_index, notes)
            elif command_type == "clear_notes_from_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._clear_notes_from_clip(track_index, clip_index)
            elif command_type == "set_clip_name":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                name = params.get("name", "")
                response["result"] = self._set_clip_name(track_index, clip_index, name)
            elif command_type == "set_arrangement_clip_name":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                name = params.get("name", "")
                response["result"] = self._set_arrangement_clip_name(track_index, clip_index, name)
            elif command_type == "set_tempo":
                tempo = params.get("tempo", 120.0)
                response["result"] = self._set_tempo(tempo)
            elif command_type == "fire_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._fire_clip(track_index, clip_index)
            elif command_type == "stop_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._stop_clip(track_index, clip_index)
            elif command_type == "delete_clip":
                response["result"] = self._delete_clip(
                    params.get("track_index", 0),
                    params.get("clip_index", 0),
                    view=params.get("view", "session"),
                    expected_name=params.get("expected_name"))
            elif command_type == "create_return_track":
                response["result"] = self._create_return_track()
            elif command_type == "write_clip_automation":
                response["result"] = self._write_clip_automation(
                    params.get("track_index", 0),
                    params.get("clip_index", 0),
                    params.get("target"),
                    params.get("points") or [],
                    view=params.get("view", "session"),
                    curve=params.get("curve", "linear"),
                    resolution=params.get("resolution", 0.0625),
                    clear_existing=params.get("clear_existing", True))
            elif command_type == "clear_clip_automation":
                response["result"] = self._clear_clip_automation(
                    params.get("track_index", 0),
                    params.get("clip_index", 0),
                    target=params.get("target"),
                    all_parameters=params.get("all_parameters", False),
                    view=params.get("view", "session"))
            elif command_type == "delete_track":
                response["result"] = self._delete_track(
                    params.get("track_index"), params.get("expected_name"))
            elif command_type == "delete_return_track":
                response["result"] = self._delete_return_track(
                    params.get("return_index"), params.get("expected_name"))
            elif command_type == "delete_device":
                response["result"] = self._delete_device(
                    params.get("track_index"),
                    params.get("device_index"),
                    params.get("track_type", "track"),
                    params.get("expected_name"))
            elif command_type == "delete_nested_device":
                response["result"] = self._delete_nested_device(
                    params.get("track_index"),
                    params.get("device_index"),
                    chain_index=params.get("chain_index"),
                    pad_note=params.get("pad_note"),
                    nested_device_index=params.get("nested_device_index", 0),
                    path=params.get("path"),
                    expected_name=params.get("expected_name"))
            elif command_type == "start_playback":
                response["result"] = self._start_playback()
            elif command_type == "stop_playback":
                response["result"] = self._stop_playback()
            elif command_type == "load_instrument_or_effect":
                track_index = params.get("track_index", 0)
                uri = params.get("uri", "")
                response["result"] = self._load_instrument_or_effect(track_index, uri)
            elif command_type == "load_browser_item":
                track_index = params.get("track_index", 0)
                item_uri = params.get("item_uri", "")
                response["result"] = self._load_browser_item(
                    track_index, item_uri, params.get("track_type", "track"))
            # ── Arrangement view commands ──────────────────────────────
            elif command_type == "switch_to_arrangement_view":
                response["result"] = self._switch_to_arrangement_view()
            elif command_type == "set_current_song_time":
                time_val = params.get("time", 0.0)
                response["result"] = self._set_current_song_time(time_val)
            elif command_type == "duplicate_session_clip_to_arrangement":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                destination_time = params.get("destination_time", 0.0)
                response["result"] = self._duplicate_session_clip_to_arrangement(
                    track_index, clip_index, destination_time)
            elif command_type == "map_rack_magnitude":
                track_index = params.get("track_index", 0)
                device_index = params.get("device_index", 0)
                macro_name = params.get("macro_name", "Magnitude")
                response["result"] = self._map_rack_magnitude(
                    track_index, device_index, macro_name)
            elif command_type == "inspect_rack":
                track_index = params.get("track_index", 0)
                device_index = params.get("device_index", 0)
                response["result"] = self._inspect_rack(track_index, device_index)
            # ── Arrangement building ───────────────────────────────────
            elif command_type == "fill_arrangement":
                response["result"] = self._fill_arrangement(
                    params.get("track_index", 0), params.get("clip_index", 0),
                    params.get("start_bar"), params.get("end_bar"),
                    replace=params.get("replace", False))
            elif command_type == "fill_arrangement_section":
                response["result"] = self._fill_arrangement_section(
                    params.get("start_bar"), params.get("end_bar"),
                    params.get("placements") or [], replace=params.get("replace", False))
            elif command_type == "set_arrangement_loop":
                response["result"] = self._set_arrangement_loop(
                    params.get("start_bar"), params.get("end_bar"), params.get("enabled", True))
            elif command_type == "get_arrangement_layout":
                response["result"] = self._get_arrangement_layout(params.get("track_indexes"))
            elif command_type == "get_locators":
                response["result"] = self._get_locators()
            elif command_type == "toggle_cue_at_playhead":
                response["result"] = self._toggle_cue_at_playhead()
            elif command_type == "rename_locator":
                response["result"] = self._rename_locator(params.get("time"), params.get("name", ""))
            # ── Note editing ───────────────────────────────────────────
            elif command_type == "modify_notes":
                response["result"] = self._modify_notes(
                    params.get("track_index", 0), params.get("clip_index", 0),
                    params.get("selection"), params.get("changes"),
                    view=params.get("view", "session"))
            elif command_type == "delete_notes":
                response["result"] = self._delete_notes(
                    params.get("track_index", 0), params.get("clip_index", 0),
                    params.get("selection"), view=params.get("view", "session"))
            # ── Groove pool ────────────────────────────────────────────
            elif command_type == "get_groove_pool":
                response["result"] = self._get_groove_pool()
            elif command_type == "load_groove":
                response["result"] = self._load_groove(params.get("uri"), params.get("name"))
            elif command_type == "assign_groove":
                response["result"] = self._assign_groove(
                    params.get("track_index", 0), params.get("clip_index", 0),
                    params.get("groove_index"))
            elif command_type == "set_groove_amount":
                response["result"] = self._set_groove_amount(params.get("amount"))
            elif command_type == "set_groove_params":
                response["result"] = self._set_groove_params(
                    params.get("groove_index", 0), params.get("timing"), params.get("random"),
                    params.get("velocity"), params.get("quantize"))
            # ── Mixer commands ─────────────────────────────────────────
            elif command_type == "set_track_volume":
                response["result"] = self._set_track_volume(
                    params.get("track_index", 0),
                    params.get("db", None),
                    params.get("value", None),
                    params.get("track_type", "track"))
            elif command_type == "set_track_panning":
                response["result"] = self._set_track_panning(
                    params.get("track_index", 0),
                    params.get("value", 0.0),
                    params.get("track_type", "track"))
            elif command_type == "set_send":
                response["result"] = self._set_send(
                    params.get("track_index", 0),
                    params.get("send_index", 0),
                    params.get("db", None),
                    params.get("value", None),
                    params.get("track_type", "track"))
            elif command_type == "set_track_mute":
                response["result"] = self._set_track_switch(
                    params.get("track_index", 0), "mute",
                    params.get("mute", True),
                    params.get("track_type", "track"))
            elif command_type == "set_track_solo":
                response["result"] = self._set_track_switch(
                    params.get("track_index", 0), "solo",
                    params.get("solo", True),
                    params.get("track_type", "track"))
            elif command_type == "set_nested_device_parameter":
                response["result"] = self._set_nested_device_parameter(
                    params.get("track_index", 0),
                    params.get("device_index", 0),
                    params.get("value"),
                    chain_index=params.get("chain_index"),
                    pad_note=params.get("pad_note"),
                    nested_device_index=params.get("nested_device_index", 0),
                    path=params.get("path"),
                    parameter_index=params.get("parameter_index"),
                    parameter_name=params.get("parameter_name"))

            elif command_type == "get_browser_item":
                uri = params.get("uri", None)
                path = params.get("path", None)
                response["result"] = self._get_browser_item(uri, path)
            elif command_type == "get_browser_categories":
                category_type = params.get("category_type", "all")
                response["result"] = self._get_browser_categories(category_type)
            elif command_type == "get_browser_items":
                path = params.get("path", "")
                item_type = params.get("item_type", "all")
                response["result"] = self._get_browser_items(path, item_type)
            # Add the new browser commands
            elif command_type == "get_browser_tree":
                category_type = params.get("category_type", "all")
                response["result"] = self.get_browser_tree(category_type)
            elif command_type == "get_browser_items_at_path":
                path = params.get("path", "")
                response["result"] = self.get_browser_items_at_path(path)
            # Read-only arrangement command
            elif command_type == "get_arrangement_clips":
                track_index = params.get("track_index", 0)
                response["result"] = self._get_arrangement_clips(track_index)
            # Dataset / state-snapshot reads
            elif command_type == "get_clip_notes":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._get_clip_notes(track_index, clip_index)
            elif command_type == "get_device_parameters":
                response["result"] = self._get_device_parameters(
                    params.get("track_index", 0), params.get("device_index", 0),
                    params.get("track_type", "track"), params.get("include_chains", True))
            elif command_type == "get_meters":
                response["result"] = self._get_meters()
            elif command_type == "search_browser":
                response["result"] = self._search_browser(
                    params.get("query", ""), params.get("roots"),
                    params.get("limit", 25), params.get("loadable_only", True))
            elif command_type == "clear_clip_groove":
                response["result"] = self._clear_clip_groove(
                    params.get("track_index", 0), params.get("clip_index", 0))
            elif command_type == "get_session_snapshot":
                include_notes = params.get("include_notes", True)
                include_params = params.get("include_params", True)
                response["result"] = self._get_session_snapshot(
                    include_notes=include_notes,
                    include_params=include_params,
                )
            elif command_type == "get_clip_automation":
                response["result"] = self._get_clip_automation(
                    params.get("track_index", 0),
                    params.get("clip_index", 0),
                    params.get("target"),
                    view=params.get("view", "session"),
                    times=params.get("times"))
            elif command_type == "get_drum_pads":
                response["result"] = self._get_drum_pads(
                    params.get("track_index", 0), params.get("device_index"))
            elif command_type == "get_nested_device_parameters":
                response["result"] = self._get_nested_device_parameters(
                    params.get("track_index", 0),
                    params.get("device_index", 0),
                    chain_index=params.get("chain_index"),
                    pad_note=params.get("pad_note"),
                    nested_device_index=params.get("nested_device_index", 0),
                    path=params.get("path"))
            elif command_type == "drain_passive_events":
                response["result"] = self._drain_passive_events()
            elif command_type == "set_device_parameter":
                response["result"] = self._set_device_parameter(
                    params.get("track_index", 0),
                    params.get("device_index", 0),
                    params.get("parameter_index"),
                    params.get("value", 0.0),
                    track_type=params.get("track_type", "track"),
                    parameter_name=params.get("parameter_name"),
                )
            else:
                response["status"] = "error"
                response["message"] = "Unknown command: " + command_type
        except Exception as e:
            self.log_message("Error processing command: " + str(e))
            self.log_message(traceback.format_exc())
            response["status"] = "error"
            response["message"] = str(e)

        return response

    # Command implementations

    def _get_script_info(self):
        """Handshake payload for MCP server version / capability checks."""
        return {
            "name": "AbletonMCP",
            "script_version": SCRIPT_VERSION,
            "protocol_version": PROTOCOL_VERSION,
            "port": DEFAULT_PORT,
            "capabilities": list(SCRIPT_CAPABILITIES),
            "features": list(SCRIPT_FEATURES),
            "snapshot_schema": "ableton_mcp_snapshot_v2",
            "passive_listeners": True,
        }
    
    def _safe_song_property(self, attr, cast, default):
        """Read self._song.<attr> with cast, returning default on common failures.
        Catches only narrow exceptions so genuine bugs still surface."""
        try:
            return cast(getattr(self._song, attr))
        except (AttributeError, TypeError, ValueError):
            return default

    def _get_session_info(self):
        """Get information about the current session"""
        try:
            result = {
                "tempo": self._song.tempo,
                "signature_numerator": self._song.signature_numerator,
                "signature_denominator": self._song.signature_denominator,
                "track_count": len(self._song.tracks),
                "return_track_count": len(self._song.return_tracks),
                "master_track": {
                    "name": "Master",
                    "volume": self._song.master_track.mixer_device.volume.value,
                    "panning": self._song.master_track.mixer_device.panning.value
                },
                # Read via _safe_song_property so an attribute missing on a
                # given Live version falls back to its default.
                "is_playing":        self._safe_song_property("is_playing",        bool,  False),
                "current_song_time": self._safe_song_property("current_song_time", float, 0.0),
                "song_length":       self._safe_song_property("song_length",       float, 0.0),
                "loop":              self._safe_song_property("loop",              bool,  False),
                "loop_start":        self._safe_song_property("loop_start",        float, 0.0),
                "loop_length":       self._safe_song_property("loop_length",       float, 0.0),
                # 0.0..1.3; a new Live 12 Set starts at 0, which silences every groove.
                "groove_amount":     self._safe_song_property("groove_amount",     float, None),
            }
            result["master_track"].update(self._output_meters(self._song.master_track))
            return result
        except Exception as e:
            self.log_message("Error getting session info: " + str(e))
            raise
    
    def _get_track_info(self, track_index):
        """Get information about a track"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            # Get clip slots
            clip_slots = []
            for slot_index, slot in enumerate(track.clip_slots):
                clip_info = None
                if slot.has_clip:
                    clip = slot.clip
                    clip_info = {
                        "name": clip.name,
                        "length": clip.length,
                        "is_playing": clip.is_playing,
                        "is_recording": clip.is_recording,
                        "groove": self._safe_attr(self._safe_attr(clip, "groove"), "name", str, None),
                    }
                
                clip_slots.append({
                    "index": slot_index,
                    "has_clip": slot.has_clip,
                    "clip": clip_info
                })
            
            # Get devices
            devices = []
            for device_index, device in enumerate(track.devices):
                devices.append({
                    "index": device_index,
                    "name": device.name,
                    "class_name": device.class_name,
                    "type": self._get_device_type(device)
                })
            
            result = {
                "index": track_index,
                "name": track.name,
                "is_audio_track": track.has_audio_input,
                "is_midi_track": track.has_midi_input,
                "mute": track.mute,
                "solo": track.solo,
                "arm": self._safe_arm(track),
                "volume": track.mixer_device.volume.value,
                "panning": track.mixer_device.panning.value,
                "clip_slots": clip_slots,
                "devices": devices
            }
            result.update(self._output_meters(track))
            return result
        except Exception as e:
            self.log_message("Error getting track info: " + str(e))
            raise
    
    def _get_meters(self):
        """Every track, return and master meter in one light read (no clip
        slots or devices), for sampling levels over time."""
        def entry(i, track):
            m = self._output_meters(track)
            return {"index": i, "name": track.name, "level": m["output_meter_level"],
                    "left": m["output_meter_left"], "right": m["output_meter_right"]}

        master = self._output_meters(self._song.master_track)
        return {
            "song_time": self._safe_song_property("current_song_time", float, 0.0),
            "is_playing": self._safe_song_property("is_playing", bool, False),
            "tracks": [entry(i, t) for i, t in enumerate(self._song.tracks)],
            "returns": [entry(i, t) for i, t in enumerate(self._song.return_tracks)],
            "master": {"level": master["output_meter_level"], "left": master["output_meter_left"],
                       "right": master["output_meter_right"]},
        }

    def _output_meters(self, track):
        """Read Live Track output meters; unsupported/invalid values are null."""
        result = {}
        for name in ("output_meter_left", "output_meter_right", "output_meter_level"):
            try:
                value = float(getattr(track, name))
                if math.isnan(value) or math.isinf(value) or not 0.0 <= value <= 1.0:
                    value = None
            except (AttributeError, RuntimeError, TypeError, ValueError, OverflowError):
                value = None
            result[name] = value
        return result

    def _safe_arm(self, track):
        """Read track.arm, returning False for tracks that have no arm state.

        Live raises RuntimeError("Master and Return Tracks have no 'Arm'
        state!") for group tracks as well as return and main tracks. A
        `getattr(track, "arm", False)` does not guard this: the attribute
        exists, so getattr's default never applies -- reading it is what
        throws, and the error is a RuntimeError rather than an AttributeError.

        Check can_be_armed first so the common path does not rely on raising,
        and keep a narrow catch for Live versions that do not expose that
        property on every track type.
        """
        try:
            if not getattr(track, "can_be_armed", False):
                return False
            return bool(track.arm)
        except (AttributeError, RuntimeError):
            return False

    def _edition_limit_dialog(self):
        """Live Intro (and Lite) refuse a track over the edition's limit with
        "Couldn't create track" and open a modal notice ("The number of return
        tracks is limited to 2 in this edition of Live", buttons OK / Upgrade
        Live). Left open it blocks the user and save_set, so close it with OK.
        Returns the notice's text, or None when no such notice is open."""
        try:
            app = self.application()
            if not app.open_dialog_count:
                return None
            message = app.current_dialog_message or ""
            if "edition of live" not in message.lower():
                return None  # someone else's dialog: never press its buttons
            app.press_current_dialog_button(0)  # OK; 1 is "Upgrade Live"
            return " ".join(message.split())
        except Exception as e:
            self.log_message("Could not read Live's dialog: " + str(e))
            return None

    def _close_edition_dialog_later(self, tries=10):
        """The notice can open a tick after the refusal; look for it then."""
        if self._edition_limit_dialog() is None and tries > 1:
            self.schedule_message(1, lambda: self._close_edition_dialog_later(tries - 1))

    def _track_refused(self, e):
        """Re-raise Live's refusal with the edition notice's text when there is one."""
        if "couldn't create track" not in str(e).lower():
            return e
        notice = self._edition_limit_dialog()
        if notice is None:
            self._close_edition_dialog_later()
            return Exception("Couldn't create track. Live refused it, most likely the "
                             "edition's limit (Live Intro: 16 tracks, 2 return tracks).")
        return Exception("Couldn't create track. Live says: " + notice)

    def _create_midi_track(self, index):
        """Create a new MIDI track at the specified index"""
        try:
            # Create the track
            try:
                self._song.create_midi_track(index)
            except Exception as e:
                raise self._track_refused(e)
            
            # Get the new track
            new_track_index = len(self._song.tracks) - 1 if index == -1 else index
            new_track = self._song.tracks[new_track_index]
            
            result = {
                "index": new_track_index,
                "name": new_track.name
            }
            return result
        except Exception as e:
            self.log_message("Error creating MIDI track: " + str(e))
            raise

    def _create_return_track(self):
        """Create a return track at the end. Returns its index."""
        try:
            try:
                self._song.create_return_track()
            except Exception as e:
                raise self._track_refused(e)
            n = len(self._song.return_tracks)
            return {
                "created": True,
                "return_track_index": n - 1,
                "return_track_count": n,
                "name": self._song.return_tracks[n - 1].name,
            }
        except Exception as e:
            self.log_message("Error creating return track: " + str(e))
            raise

    def _create_audio_track(self, index):
        """Create a new audio track at the specified index"""
        try:
            # Create the track
            try:
                self._song.create_audio_track(index)
            except Exception as e:
                raise self._track_refused(e)

            # Get the new track
            new_track_index = len(self._song.tracks) - 1 if index == -1 else index
            new_track = self._song.tracks[new_track_index]

            result = {
                "index": new_track_index,
                "name": new_track.name
            }
            return result
        except Exception as e:
            self.log_message("Error creating audio track: " + str(e))
            raise

    # ------------------------------------------------------------------
    # Mixer
    # ------------------------------------------------------------------

    def _resolve_track(self, track_index, track_type="track"):
        """Resolve a mixer target to a Live track object.

        track_type is one of "track", "return" or "master". For "master" the
        index is ignored.
        """
        track_type = (track_type or "track").lower()
        if track_type == "master":
            return self._song.master_track
        if track_type == "return":
            tracks = self._song.return_tracks
        elif track_type == "track":
            tracks = self._song.tracks
        else:
            raise Exception("Unknown track_type '%s' (expected track, return or master)" % track_type)
        if track_index < 0 or track_index >= len(tracks):
            raise IndexError("%s index %s out of range (have %d)" % (track_type, track_index, len(tracks)))
        return tracks[track_index]

    def _db_for_value(self, param, value):
        """Return the dB a normalized parameter value displays as in Live.

        Live's fader taper has no published closed form, so rather than
        approximating it we ask Live what the value actually reads as and
        parse that. This stays correct across Live versions.
        """
        text = param.str_for_value(value)
        if not isinstance(text, str):
            try:
                text = text.encode("utf-8")
            except Exception:
                text = str(text)
        # Normalize the unicode minus Live uses and locale decimal commas.
        text = text.replace("\xe2\x88\x92", "-").replace("−", "-")
        text = text.replace("dB", "").replace(",", ".").strip()
        if "inf" in text.lower():
            return float("-inf")
        cleaned = "".join([c for c in text if c.isdigit() or c in "-+."])
        try:
            return float(cleaned)
        except Exception:
            raise Exception("Could not parse dB from Live display '%s'" % param.str_for_value(value))

    def _value_for_db(self, param, target_db):
        """Find the normalized value whose display matches target_db.

        dB rises monotonically with the fader value, so bisect against Live's
        own readout. ~40 steps exhausts float precision over the 0..1 range.

        Accuracy is bounded by Live's display resolution of 0.01 dB, which is
        two orders of magnitude below audibility. Targets outside the fader
        range clamp to its ends rather than raising.
        """
        target_db = float(target_db)
        low, high = param.min, param.max
        if target_db <= self._db_for_value(param, low):
            return low
        if target_db >= self._db_for_value(param, high):
            return high
        for _ in range(40):
            mid = (low + high) / 2.0
            if self._db_for_value(param, mid) < target_db:
                low = mid
            else:
                high = mid
        return (low + high) / 2.0

    def _param_report(self, param):
        """Describe a mixer parameter as raw value, dB and Live's own display."""
        report = {
            "value": param.value,
            "display": param.str_for_value(param.value),
        }
        try:
            report["db"] = self._db_for_value(param, param.value)
        except Exception:
            # panning and other non-dB parameters simply have no dB reading
            report["db"] = None
        return report

    def _apply_param(self, param, db=None, value=None):
        """Set a mixer parameter from either a dB target or a raw 0..1 value."""
        if value is not None:
            param.value = max(param.min, min(param.max, float(value)))
        elif db is not None:
            param.value = self._value_for_db(param, db)
        else:
            raise Exception("Provide either 'db' or 'value'")
        return self._param_report(param)

    def _get_mixer(self, track_index, track_type="track"):
        """Read volume, panning and sends for a mixer target."""
        try:
            track = self._resolve_track(track_index, track_type)
            mixer = track.mixer_device
            sends = []
            # The master track has no sends.
            for i, send in enumerate(getattr(mixer, "sends", []) or []):
                entry = self._param_report(send)
                entry["index"] = i
                entry["name"] = send.name
                sends.append(entry)
            is_master = (track_type or "track").lower() == "master"
            return {
                "name": track.name,
                "track_type": (track_type or "track").lower(),
                "volume": self._param_report(mixer.volume),
                "panning": self._param_report(mixer.panning),
                "sends": sends,
                # The master track has no mute or solo.
                "mute": None if is_master else bool(track.mute),
                "solo": None if is_master else bool(track.solo),
            }
        except Exception as e:
            self.log_message("Error getting mixer: " + str(e))
            raise

    def _set_track_volume(self, track_index, db=None, value=None, track_type="track"):
        """Set a track's volume, either to a dB target or a raw 0..1 value."""
        try:
            track = self._resolve_track(track_index, track_type)
            result = self._apply_param(track.mixer_device.volume, db, value)
            result["name"] = track.name
            return result
        except Exception as e:
            self.log_message("Error setting track volume: " + str(e))
            raise

    def _set_track_panning(self, track_index, value, track_type="track"):
        """Set a track's pan position. -1.0 is hard left, 1.0 is hard right."""
        try:
            track = self._resolve_track(track_index, track_type)
            param = track.mixer_device.panning
            param.value = max(param.min, min(param.max, float(value)))
            result = self._param_report(param)
            result["name"] = track.name
            return result
        except Exception as e:
            self.log_message("Error setting track panning: " + str(e))
            raise

    def _set_send(self, track_index, send_index, db=None, value=None, track_type="track"):
        """Set one of a track's send levels."""
        try:
            track = self._resolve_track(track_index, track_type)
            sends = getattr(track.mixer_device, "sends", []) or []
            if send_index < 0 or send_index >= len(sends):
                raise IndexError("Send index %s out of range (track '%s' has %d sends)"
                                 % (send_index, track.name, len(sends)))
            send = sends[send_index]
            result = self._apply_param(send, db, value)
            result["name"] = track.name
            result["send"] = send.name
            result["index"] = send_index
            return result
        except Exception as e:
            self.log_message("Error setting send: " + str(e))
            raise

    def _set_track_switch(self, track_index, attr, on, track_type="track"):
        """Set a track's mute or solo button (attr is "mute" or "solo")."""
        try:
            if (track_type or "track").lower() == "master":
                raise Exception("The master track has no %s" % attr)
            track = self._resolve_track(track_index, track_type)
            setattr(track, attr, bool(on))
            return {"name": track.name, attr: bool(getattr(track, attr))}
        except Exception as e:
            self.log_message("Error setting track %s: %s" % (attr, str(e)))
            raise

    def _set_track_name(self, track_index, name):
        """Set the name of a track"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            # Set the name
            track = self._song.tracks[track_index]
            track.name = name
            
            result = {
                "name": track.name
            }
            return result
        except Exception as e:
            self.log_message("Error setting track name: " + str(e))
            raise
    
    def _create_clip(self, track_index, clip_index, length):
        """Create a new MIDI clip in the specified track and clip slot"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            # Check if the clip slot already has a clip
            if clip_slot.has_clip:
                raise Exception("Clip slot already has a clip")
            
            # Create the clip
            clip_slot.create_clip(length)
            
            result = {
                "name": clip_slot.clip.name,
                "length": clip_slot.clip.length
            }
            return result
        except Exception as e:
            self.log_message("Error creating clip: " + str(e))
            raise

    def _create_audio_clip(self, track_index, clip_index, path):
        """Create an audio clip in the specified audio track clip slot by importing a file.

        Requires Ableton Live 12.0.5 or newer (the underlying
        ClipSlot.create_audio_clip Live API was introduced in 12.0.5; it is
        not available in earlier 12.0.x releases).
        """
        try:
            if not path:
                raise ValueError("Audio file path is required")

            if not os.path.isabs(path):
                raise ValueError("Audio file path must be absolute (got: %s)" % path)

            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if getattr(track, "has_midi_input", False) or not getattr(track, "has_audio_input", True):
                raise ValueError("Track %d is not an audio track" % track_index)

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")

            clip_slot = track.clip_slots[clip_index]

            if clip_slot.has_clip:
                raise Exception("Clip slot already has a clip")

            if not hasattr(clip_slot, "create_audio_clip"):
                raise Exception(
                    "ClipSlot.create_audio_clip is unavailable in this Ableton Live "
                    "version. Requires Live 12.0.5 or newer."
                )

            clip_slot.create_audio_clip(path)

            result = {
                "name": clip_slot.clip.name,
                "length": clip_slot.clip.length,
                "is_audio_clip": clip_slot.clip.is_audio_clip
            }
            return result
        except Exception as e:
            self.log_message("Error creating audio clip: " + str(e))
            raise

    def _add_notes_to_clip(self, track_index, clip_index, notes):
        """Add MIDI notes to a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            clip = clip_slot.clip
            
            # Convert note data to Live's format
            live_notes = []
            for note in notes:
                pitch = note.get("pitch", 60)
                start_time = note.get("start_time", 0.0)
                duration = note.get("duration", 0.25)
                velocity = note.get("velocity", 100)
                mute = note.get("mute", False)
                
                live_notes.append((pitch, start_time, duration, velocity, mute))
            
            # Add the notes
            clip.set_notes(tuple(live_notes))
            
            result = {
                "note_count": len(notes)
            }
            return result
        except Exception as e:
            self.log_message("Error adding notes to clip: " + str(e))
            raise
    
    def _set_clip_name(self, track_index, clip_index, name):
        """Set the name of a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            clip = clip_slot.clip
            clip.name = name
            
            result = {
                "name": clip.name
            }
            return result
        except Exception as e:
            self.log_message("Error setting clip name: " + str(e))
            raise

    def _set_arrangement_clip_name(self, track_index, clip_index, name):
        """Set the name of a clip placed in the Arrangement timeline.

        clip_index indexes into track.arrangement_clips, in the same order
        as returned by _get_arrangement_clips (i.e. ordered by start_time).
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]
            arrangement_clips = list(track.arrangement_clips)

            if clip_index < 0 or clip_index >= len(arrangement_clips):
                raise IndexError("Clip index out of range")

            clip = arrangement_clips[clip_index]
            clip.name = name

            result = {
                "name": clip.name
            }
            return result
        except Exception as e:
            self.log_message("Error setting arrangement clip name: " + str(e))
            raise

    def _set_tempo(self, tempo):
        """Set the tempo of the session"""
        try:
            self._song.tempo = tempo
            
            result = {
                "tempo": self._song.tempo
            }
            return result
        except Exception as e:
            self.log_message("Error setting tempo: " + str(e))
            raise
    
    def _fire_clip(self, track_index, clip_index):
        """Fire a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            clip_slot.fire()
            
            result = {
                "fired": True
            }
            return result
        except Exception as e:
            self.log_message("Error firing clip: " + str(e))
            raise
    
    def _stop_clip(self, track_index, clip_index):
        """Stop a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            clip_slot.stop()
            
            result = {
                "stopped": True
            }
            return result
        except Exception as e:
            self.log_message("Error stopping clip: " + str(e))
            raise

    # ── Deletes ─────────────────────────────────────────────────────────────────
    # Each takes explicit indexes, deletes exactly one thing, and reports its
    # name. expected_name, when given, must match the target, which guards
    # against indexes that shifted after an earlier delete.

    def _check_expected_name(self, kind, actual, expected_name):
        if expected_name is not None and actual != expected_name:
            raise ValueError("Refusing to delete: %s is named '%s', not '%s'"
                             % (kind, actual, expected_name))

    def _delete_clip(self, track_index, clip_index, view="session", expected_name=None):
        """Delete one Session clip (clip_index = slot) or Arrangement clip
        (clip_index = position in track.arrangement_clips, as listed by
        get_arrangement_clips)."""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if view == "arrangement":
                clips = list(track.arrangement_clips)
                if clip_index < 0 or clip_index >= len(clips):
                    raise IndexError("Arrangement clip index %s out of range (track '%s' has %d)"
                                     % (clip_index, track.name, len(clips)))
                clip = clips[clip_index]
                self._check_expected_name("arrangement clip %d" % clip_index, clip.name, expected_name)
                name, start = clip.name, float(clip.start_time)
                track.delete_clip(clip)
                return {"deleted": True, "view": view, "name": name,
                        "track_name": track.name, "start_time": start}
            if view != "session":
                raise ValueError("view must be 'session' or 'arrangement', got '%s'" % view)

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")

            clip_slot = track.clip_slots[clip_index]

            if not clip_slot.has_clip:
                return {"deleted": False, "view": view, "reason": "Clip slot was already empty"}

            name = clip_slot.clip.name
            self._check_expected_name("clip in slot %d" % clip_index, name, expected_name)
            clip_slot.delete_clip()

            return {"deleted": True, "view": view, "name": name, "track_name": track.name}
        except Exception as e:
            self.log_message("Error deleting clip: " + str(e))
            raise

    def _delete_track(self, track_index, expected_name=None):
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index %s out of range (have %d tracks)"
                                 % (track_index, len(self._song.tracks)))
            name = self._song.tracks[track_index].name
            self._check_expected_name("track %d" % track_index, name, expected_name)
            self._song.delete_track(track_index)
            return {"deleted": True, "name": name, "track_count": len(self._song.tracks)}
        except Exception as e:
            self.log_message("Error deleting track: " + str(e))
            raise

    def _delete_return_track(self, return_index, expected_name=None):
        try:
            returns = self._song.return_tracks
            if return_index < 0 or return_index >= len(returns):
                raise IndexError("Return track index %s out of range (have %d)"
                                 % (return_index, len(returns)))
            name = returns[return_index].name
            self._check_expected_name("return track %d" % return_index, name, expected_name)
            self._song.delete_return_track(return_index)
            return {"deleted": True, "name": name,
                    "return_track_count": len(self._song.return_tracks)}
        except Exception as e:
            self.log_message("Error deleting return track: " + str(e))
            raise

    def _delete_device(self, track_index, device_index, track_type="track", expected_name=None):
        try:
            track = self._resolve_track(track_index, track_type)
            devices = list(track.devices)
            if device_index < 0 or device_index >= len(devices):
                raise IndexError("Device index %s out of range (track '%s' has %d devices)"
                                 % (device_index, track.name, len(devices)))
            name = devices[device_index].name
            self._check_expected_name("device %d" % device_index, name, expected_name)
            track.delete_device(device_index)
            return {"deleted": True, "name": name, "track_name": track.name}
        except Exception as e:
            self.log_message("Error deleting device: " + str(e))
            raise

    def _delete_nested_device(self, track_index, device_index, chain_index=None, pad_note=None,
                              nested_device_index=0, path=None, expected_name=None):
        try:
            device, location, chain, index = self._resolve_nested_device(
                track_index, device_index, chain_index, pad_note, nested_device_index, path)
            self._check_expected_name("nested device", device.name, expected_name)
            name = device.name
            chain.delete_device(index)
            return {"deleted": True, "name": name, "location": location}
        except Exception as e:
            self.log_message("Error deleting nested device: " + str(e))
            raise


    def _start_playback(self):
        """Start playing the session"""
        try:
            self._song.start_playing()
            
            result = {
                "playing": self._song.is_playing
            }
            return result
        except Exception as e:
            self.log_message("Error starting playback: " + str(e))
            raise
    
    def _stop_playback(self):
        """Stop playing the session"""
        try:
            self._song.stop_playing()
            
            result = {
                "playing": self._song.is_playing
            }
            return result
        except Exception as e:
            self.log_message("Error stopping playback: " + str(e))
            raise
    
    # ── Arrangement view implementations ──────────────────────────────────────

    def _switch_to_arrangement_view(self):
        """Switch Ableton's main window to the Arrangement view"""
        try:
            self.application().view.show_view("Arranger")
            return {"view": "Arranger"}
        except Exception as e:
            self.log_message("Error switching to arrangement view: " + str(e))
            raise

    def _set_current_song_time(self, time_val):
        """Move the arrangement playhead to a position in beats"""
        try:
            self._song.current_song_time = float(time_val)
            return {"current_song_time": self._song.current_song_time}
        except Exception as e:
            self.log_message("Error setting current song time: " + str(e))
            raise

    def _get_arrangement_clips(self, track_index):
        """Return all clips placed in the Arrangement timeline for a track.

        Each clip dict contains:
          name, start_time, end_time, length, color,
          is_midi_clip, is_audio_clip, is_playing
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]
            clips = []

            # track.arrangement_clips is available in Live 11 / 12
            for clip in track.arrangement_clips:
                clips.append({
                    "name": clip.name,
                    "start_time": clip.start_time,
                    "end_time": clip.end_time,
                    "length": clip.length,
                    "color": clip.color,
                    "is_midi_clip": clip.is_midi_clip,
                    "is_audio_clip": clip.is_audio_clip,
                    "is_playing": clip.is_playing
                })

            return {
                "track_index": track_index,
                "track_name": track.name,
                "clip_count": len(clips),
                "clips": clips
            }
        except Exception as e:
            self.log_message("Error getting arrangement clips: " + str(e))
            raise

    def _clear_notes_from_clip(self, track_index, clip_index):
        """Remove all MIDI notes from a Session clip.

        Pairs with _add_notes_to_clip to make a real replace (clear, then add),
        which the write-only API otherwise can't do. Counts notes first so the
        result can report how many were removed.
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")

            clip_slot = track.clip_slots[clip_index]

            if not clip_slot.has_clip:
                raise Exception("No clip in slot")

            clip = clip_slot.clip

            if not clip.is_midi_clip:
                raise Exception("Clip is not a MIDI clip; no notes to clear")

            length = clip.length

            # Count existing notes for the report (best-effort; never fatal).
            cleared = 0
            try:
                getter = getattr(clip, "get_notes_extended", None)
                if getter is not None:
                    cleared = len(list(getter(0, 128, 0.0, length)))
                else:
                    cleared = len(list(clip.get_notes(0.0, 0, length, 128)))
            except Exception:
                cleared = 0

            # Remove every note across the full pitch/time range. Prefer the
            # modern API (Live 11+); fall back to the legacy signature. Argument
            # order mirrors the get/remove _extended family:
            #   remove_notes_extended(from_pitch, pitch_span, from_time, time_span)
            # vs the legacy remove_notes(from_time, from_pitch, time_span, pitch_span).
            remover = getattr(clip, "remove_notes_extended", None)
            if remover is not None:
                remover(0, 128, 0.0, length)
            else:
                clip.remove_notes(0.0, 0, length, 128)

            return {
                "track_index": track_index,
                "clip_index": clip_index,
                "clip_name": clip.name,
                "cleared_count": cleared,
            }
        except Exception as e:
            self.log_message("Error clearing notes from clip: " + str(e))
            raise

    def _duplicate_session_clip_to_arrangement(self, track_index, clip_index, destination_time):
        """Copy a Session-view clip into the Arrangement timeline.

        Uses the real Live API:
          track.duplicate_clip_to_arrangement(clip, destination_time)

        Available in Live 11 / 12.  destination_time is in beats from the
        start of the arrangement.
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip slot index out of range")

            clip_slot = track.clip_slots[clip_index]

            if not clip_slot.has_clip:
                raise Exception(
                    "No clip in slot " + str(clip_index) +
                    " on track " + str(track_index)
                )

            clip = clip_slot.clip

            # Duplicate to arrangement at the requested beat position
            track.duplicate_clip_to_arrangement(clip, float(destination_time))

            return {
                "success": True,
                "track_index": track_index,
                "track_name": track.name,
                "clip_name": clip.name,
                "destination_time": destination_time
            }
        except Exception as e:
            self.log_message("Error duplicating clip to arrangement: " + str(e))
            raise

    # ── Browser implementations ───────────────────────────────────────────────

    def _get_browser_item(self, uri, path):
        """Get a browser item by URI or path"""
        try:
            # Access the application's browser instance instead of creating a new one
            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
                
            result = {
                "uri": uri,
                "path": path,
                "found": False
            }
            
            # Try to find by URI first if provided
            if uri:
                item = self._find_browser_item_by_uri(app.browser, uri)
                if item:
                    result["found"] = True
                    result["item"] = {
                        "name": item.name,
                        "is_folder": item.is_folder,
                        "is_device": item.is_device,
                        "is_loadable": item.is_loadable,
                        "uri": item.uri
                    }
                    return result
            
            # If URI not provided or not found, try by path
            if path:
                # Parse the path and navigate to the specified item
                path_parts = path.split("/")
                
                # Determine the root based on the first part
                current_item = None
                if path_parts[0].lower() == "instruments":
                    current_item = app.browser.instruments
                elif path_parts[0].lower() == "sounds":
                    current_item = app.browser.sounds
                elif path_parts[0].lower() == "drums":
                    current_item = app.browser.drums
                elif path_parts[0].lower() == "audio_effects":
                    current_item = app.browser.audio_effects
                elif path_parts[0].lower() == "midi_effects":
                    current_item = app.browser.midi_effects
                else:
                    # Default to instruments if not specified
                    current_item = app.browser.instruments
                    # Don't skip the first part in this case
                    path_parts = ["instruments"] + path_parts
                
                # Navigate through the path
                for i in range(1, len(path_parts)):
                    part = path_parts[i]
                    if not part:  # Skip empty parts
                        continue
                    
                    found = False
                    for child in current_item.children:
                        if child.name.lower() == part.lower():
                            current_item = child
                            found = True
                            break
                    
                    if not found:
                        result["error"] = "Path part '{0}' not found".format(part)
                        return result
                
                # Found the item
                result["found"] = True
                result["item"] = {
                    "name": current_item.name,
                    "is_folder": current_item.is_folder,
                    "is_device": current_item.is_device,
                    "is_loadable": current_item.is_loadable,
                    "uri": current_item.uri
                }
            
            return result
        except Exception as e:
            self.log_message("Error getting browser item: " + str(e))
            self.log_message(traceback.format_exc())
            raise   
    
    
    
    def _load_instrument_or_effect(self, track_index, uri):
        """Load an instrument or effect onto a track by its browser URI.

        The command dispatcher above calls this method, but it was never
        defined, and "load_instrument_or_effect" was missing from the list of
        main-thread commands as well, so the command fell through to the final
        "Unknown command" branch. Loading a device is exactly what
        _load_browser_item does, so delegate to it; the only difference is the
        parameter name the MCP server uses ("uri" vs "item_uri").
        """
        return self._load_browser_item(track_index, uri)

    def _load_browser_item(self, track_index, item_uri, track_type="track"):
        """Load a browser item onto a track, return track or the master by URI"""
        try:
            track = self._resolve_track(track_index, track_type)

            # Access the application's browser instance instead of creating a new one
            app = self.application()
            
            # Find the browser item by URI
            item = self._find_browser_item_by_uri(app.browser, item_uri)
            
            if not item:
                raise ValueError("Browser item with URI '{0}' not found".format(item_uri))
            
            # Select the track
            self._song.view.selected_track = track
            
            # Load the item
            app.browser.load_item(item)
            
            result = {
                "loaded": True,
                "item_name": item.name,
                "track_name": track.name,
                "track_type": (track_type or "track").lower(),
                "uri": item_uri,
                "devices_after": [d.name for d in track.devices],
            }
            return result
        except Exception as e:
            self.log_message("Error loading browser item: {0}".format(str(e)))
            self.log_message(traceback.format_exc())
            raise
    
    # Substring markers that point a URI at a likely root. Unmatched URIs fall
    # back to the default search order.
    _URI_ROOT_HINTS = (
        ('plugins',       ('vst:', 'vst3:', 'au:', 'query:plugins', 'plugin#')),
        ('max_for_live',  ('max for live', 'maxforlive', 'm4l', 'query:max')),
        ('user_library',  ('user library', 'userlibrary', 'query:user library', 'query:user-library')),
        ('packs',         ('query:packs', '/packs/')),
        ('samples',       ('query:samples', 'sample:', '/samples/')),
        ('drums',         ('query:drums', '/drums/')),
        ('instruments',   ('query:instruments', '/instruments/')),
        ('sounds',        ('query:sounds', '/sounds/')),
        ('audio_effects', ('query:audio effects', 'audioeffects', '/audio_effects/')),
        ('midi_effects',  ('query:midi effects', 'midieffects', '/midi_effects/')),
    )

    def _order_roots_by_uri(self, roots, uri):
        """Reorder ``roots`` so the URI's likely root is walked first."""
        if not isinstance(uri, (bytes, str)) or not uri:
            return roots
        lowered = uri.lower()
        for attr, markers in self._URI_ROOT_HINTS:
            if any(m in lowered for m in markers):
                head = [(a, r) for (a, r) in roots if a == attr]
                tail = [(a, r) for (a, r) in roots if a != attr]
                return head + tail
        return roots

    def _find_browser_item_by_uri(self, browser_or_item, uri, max_depth=10, current_depth=0):
        """Find a browser item by its URI.

        Top-level lookups are memoised on ``self._uri_cache`` so repeated
        loads of the same URI don't re-walk the entire browser tree.
        """
        if current_depth == 0:
            cache = getattr(self, '_uri_cache', None)
            if cache is None:
                self._uri_cache = cache = {}
            if uri in cache:
                return cache[uri]
            result = self._walk_browser_for_uri(browser_or_item, uri, max_depth, 0)
            if result is not None:
                cache[uri] = result
            return result
        return self._walk_browser_for_uri(browser_or_item, uri, max_depth, current_depth)

    def _walk_browser_for_uri(self, browser_or_item, uri, max_depth, current_depth):
        """Recursive walk used by :py:meth:`_find_browser_item_by_uri`."""
        try:
            # Check if this is the item we're looking for
            if hasattr(browser_or_item, 'uri') and browser_or_item.uri == uri:
                return browser_or_item

            # Stop recursion if we've reached max depth
            if current_depth >= max_depth:
                return None

            # Check if this is a browser with root categories
            if hasattr(browser_or_item, 'instruments'):
                roots = [
                    ('instruments', browser_or_item.instruments),
                    ('sounds', browser_or_item.sounds),
                    ('drums', browser_or_item.drums),
                    ('audio_effects', browser_or_item.audio_effects),
                    ('midi_effects', browser_or_item.midi_effects),
                ]
                for extra_attr in ('plugins', 'max_for_live', 'user_library', 'packs', 'samples'):
                    if hasattr(browser_or_item, extra_attr):
                        try:
                            roots.append((extra_attr, getattr(browser_or_item, extra_attr)))
                        except (AttributeError, RuntimeError) as e:
                            self.log_message("Could not access browser.{0}: {1}".format(extra_attr, str(e)))

                for _attr, category in self._order_roots_by_uri(roots, uri):
                    item = self._find_browser_item_by_uri(category, uri, max_depth, current_depth + 1)
                    if item:
                        return item

                return None

            # Check if this item has children
            if hasattr(browser_or_item, 'children') and browser_or_item.children:
                for child in browser_or_item.children:
                    item = self._find_browser_item_by_uri(child, uri, max_depth, current_depth + 1)
                    if item:
                        return item

            return None
        except Exception as e:
            self.log_message("Error finding browser item by URI: {0}".format(str(e)))
            return None
    
    # Helper methods

    def _find_blend_parameter(self, device):
        """Find Dry/Wet, Mix, or Amount on a device for Magnitude mapping."""
        preferred = ("Dry/Wet", "Dry Wet", "Mix", "Amount")
        by_name = {}
        for param in device.parameters:
            try:
                by_name[param.name] = param
            except Exception:
                continue
        for name in preferred:
            if name in by_name:
                return by_name[name], name
        # Case-insensitive fallback
        lowered = dict((k.lower(), (v, k)) for k, v in by_name.items())
        for name in preferred:
            hit = lowered.get(name.lower())
            if hit:
                return hit[0], hit[1]
        return None, None

    def _inspect_rack(self, track_index, device_index=0):
        """Inspect a rack's nested devices and blend parameters."""
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index out of range")
        track = self._song.tracks[track_index]
        if device_index < 0 or device_index >= len(track.devices):
            raise IndexError("Device index out of range")
        rack = track.devices[device_index]
        if not getattr(rack, "can_have_chains", False):
            raise ValueError("Device '{0}' is not a rack".format(rack.name))

        devices_info = []
        for chain_index, chain in enumerate(rack.chains):
            for nested in chain.devices:
                blend, blend_name = self._find_blend_parameter(nested)
                param_names = []
                try:
                    param_names = [p.name for p in nested.parameters]
                except Exception:
                    pass
                devices_info.append({
                    "chain_index": chain_index,
                    "name": nested.name,
                    "class_name": nested.class_name,
                    "blend_param": blend_name,
                    "parameters": param_names,
                })

        return {
            "track_index": track_index,
            "device_index": device_index,
            "rack_name": rack.name,
            "has_macro_map": hasattr(rack, "macro_map"),
            "has_rename_macro": hasattr(rack, "rename_macro"),
            "macros_mapped": list(getattr(rack, "macros_mapped", [])),
            "devices": devices_info,
        }

    def _map_rack_magnitude(self, track_index, device_index=0, macro_name="Magnitude"):
        """Rename Macro 1 and map nested Dry/Wet (or Mix/Amount) params to it."""
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index out of range")
        track = self._song.tracks[track_index]
        if device_index < 0 or device_index >= len(track.devices):
            raise IndexError("Device index out of range")
        rack = track.devices[device_index]
        if not getattr(rack, "can_have_chains", False):
            raise ValueError("Device '{0}' is not a rack".format(rack.name))
        if not hasattr(rack, "macro_map"):
            raise RuntimeError(
                "RackDevice.macro_map is unavailable in this Live version")

        # Ensure at least one macro is visible
        try:
            visible = int(getattr(rack, "visible_macro_count", 1) or 1)
            while visible < 1 and hasattr(rack, "add_macro"):
                rack.add_macro()
                visible = int(rack.visible_macro_count)
        except Exception as e:
            self.log_message("Could not adjust visible macros: {0}".format(e))

        if hasattr(rack, "rename_macro"):
            rack.rename_macro(0, macro_name)
        else:
            # Fallback: Macro 1 is usually parameters[1] (0 = Device On)
            try:
                if len(rack.parameters) > 1:
                    rack.parameters[1].name = macro_name
            except Exception:
                pass

        mapped = []
        skipped = []
        for chain_index, chain in enumerate(rack.chains):
            for nested in chain.devices:
                blend, blend_name = self._find_blend_parameter(nested)
                if not blend:
                    skipped.append({
                        "device": nested.name,
                        "reason": "no Dry/Wet, Mix, or Amount parameter",
                    })
                    continue
                try:
                    rack.macro_map(0, blend)
                    mapped.append({
                        "device": nested.name,
                        "parameter": blend_name,
                        "chain_index": chain_index,
                    })
                except Exception as e:
                    skipped.append({
                        "device": nested.name,
                        "parameter": blend_name,
                        "reason": str(e),
                    })

        return {
            "rack_name": rack.name,
            "macro_name": macro_name,
            "macro_index": 0,
            "mapped": mapped,
            "skipped": skipped,
            "macros_mapped": list(getattr(rack, "macros_mapped", [])),
        }
    
    def _get_device_type(self, device):
        """Get the type of a device"""
        try:
            # Simple heuristic - in a real implementation you'd look at the device class
            if device.can_have_drum_pads:
                return "drum_machine"
            elif device.can_have_chains:
                return "rack"
            elif "instrument" in device.class_display_name.lower():
                return "instrument"
            elif "audio_effect" in device.class_name.lower():
                return "audio_effect"
            elif "midi_effect" in device.class_name.lower():
                return "midi_effect"
            else:
                return "unknown"
        except:
            return "unknown"

    # ── Racks: drum pads and nested devices ─────────────────────────────────────

    _NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")

    def _note_name(self, note):
        """Live's octave numbering: MIDI 36 is C1, 60 is C3."""
        return "%s%d" % (self._NOTE_NAMES[note % 12], note // 12 - 2)

    def _track_device(self, track_index, device_index):
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index out of range")
        track = self._song.tracks[track_index]
        if device_index < 0 or device_index >= len(track.devices):
            raise IndexError("Device index %s out of range (track '%s' has %d devices)"
                             % (device_index, track.name, len(track.devices)))
        return track, track.devices[device_index]

    def _summarize_device(self, device, index):
        return {
            "index": index,
            "name": device.name,
            "class_name": device.class_name,
            "type": self._get_device_type(device),
            "is_rack": bool(getattr(device, "can_have_chains", False)),
        }

    def _rack_chain_index(self, rack, chain, note):
        """Index of a drum pad's chain in rack.chains (which nested addressing
        by chain_index uses), matched on the chain's trigger note."""
        for i, candidate in enumerate(rack.chains):
            if self._safe_attr(candidate, "in_note", int, None) == note and candidate.name == chain.name:
                return i
        return None

    def _get_drum_pads(self, track_index, device_index=None):
        """List the pads of a Drum Rack that hold something."""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            track = self._song.tracks[track_index]
            if device_index is None:
                racks = [i for i, d in enumerate(track.devices)
                         if getattr(d, "can_have_drum_pads", False)]
                if len(racks) != 1:
                    raise ValueError(
                        "Track '%s' has %d top-level Drum Racks; pass device_index"
                        % (track.name, len(racks)))
                device_index = racks[0]
            track, rack = self._track_device(track_index, device_index)
            if not getattr(rack, "can_have_drum_pads", False):
                raise ValueError("Device '%s' (index %d) is not a Drum Rack"
                                 % (rack.name, device_index))

            pads = []
            for pad in rack.drum_pads:
                chains = list(pad.chains)
                if not chains:
                    continue
                pads.append({
                    "note": pad.note,
                    "note_name": self._note_name(pad.note),
                    "name": pad.name,
                    "mute": bool(pad.mute),
                    "solo": bool(pad.solo),
                    "chains": [{
                        "chain_index": self._rack_chain_index(rack, chain, pad.note),
                        "name": chain.name,
                        "devices": [self._summarize_device(d, i)
                                    for i, d in enumerate(chain.devices)],
                    } for chain in chains],
                })
            return {
                "track_index": track_index,
                "device_index": device_index,
                "rack_name": rack.name,
                "pad_count": len(pads),
                "pads": pads,
            }
        except Exception as e:
            self.log_message("Error getting drum pads: " + str(e))
            raise

    def _resolve_nested_device(self, track_index, device_index, chain_index=None,
                               pad_note=None, nested_device_index=0, path=None):
        """Find a device inside a rack.

        Exactly one of chain_index (index into rack.chains, any rack type) or
        pad_note (Drum Racks only) picks the chain; nested_device_index picks
        the device in it. path continues deeper as [chain, device, ...] pairs,
        e.g. a drum pad's Instrument Rack -> its Simpler is path=[0, 0].
        Returns (device, location string, parent chain, index in that chain).
        """
        track, rack = self._track_device(track_index, device_index)
        if not getattr(rack, "can_have_chains", False):
            raise ValueError("Device '%s' (index %d) is not a rack" % (rack.name, device_index))
        if (chain_index is None) == (pad_note is None):
            raise ValueError("Give exactly one of chain_index or pad_note")

        location = [rack.name]
        if pad_note is not None:
            if not getattr(rack, "can_have_drum_pads", False):
                raise ValueError("pad_note only applies to Drum Racks; '%s' is not one, use chain_index"
                                 % rack.name)
            if pad_note < 0 or pad_note > 127:
                raise IndexError("pad_note must be 0-127")
            pad = next((p for p in rack.drum_pads if p.note == pad_note), None)
            chains = list(pad.chains) if pad is not None else []
            if not chains:
                raise ValueError("Pad %d (%s) is empty" % (pad_note, self._note_name(pad_note)))
            if len(chains) > 1:
                raise ValueError("Pad %d (%s) has %d layered chains; pass chain_index from get_drum_pads"
                                 % (pad_note, self._note_name(pad_note), len(chains)))
            chain = chains[0]
            location.append("%s (%s)" % (pad.name, self._note_name(pad_note)))
        else:
            if chain_index < 0 or chain_index >= len(rack.chains):
                raise IndexError("chain_index %s out of range ('%s' has %d chains)"
                                 % (chain_index, rack.name, len(rack.chains)))
            chain = rack.chains[chain_index]
            location.append("chain %d '%s'" % (chain_index, chain.name))

        steps = [nested_device_index] + list(path or [])
        if len(steps) % 2 != 1:
            raise ValueError("path must be [chain_index, device_index] pairs")
        device = None
        for i, step in enumerate(steps):
            if i % 2 == 0:
                devices = list(chain.devices)
                if step < 0 or step >= len(devices):
                    raise IndexError("device index %s out of range ('%s' has %d devices)"
                                     % (step, chain.name, len(devices)))
                device = devices[step]
                location.append(device.name)
            else:
                if not getattr(device, "can_have_chains", False):
                    raise ValueError("'%s' is not a rack, so path cannot go deeper" % device.name)
                if step < 0 or step >= len(device.chains):
                    raise IndexError("chain index %s out of range ('%s' has %d chains)"
                                     % (step, device.name, len(device.chains)))
                chain = device.chains[step]
                location.append("chain %d '%s'" % (step, chain.name))
        # steps ends on a device step, so chain is that device's parent.
        return device, " > ".join(location), chain, steps[-1]

    def _pick_parameter(self, device, parameter_index=None, parameter_name=None):
        """Exactly one of index or name (case-insensitive, whitespace-trimmed
        exact match). Returns (index, parameter)."""
        params = list(device.parameters)
        if (parameter_index is None) == (parameter_name is None):
            raise ValueError("Give exactly one of parameter_index or parameter_name")
        if parameter_name is not None:
            wanted = parameter_name.strip().lower()
            matches = [i for i, p in enumerate(params) if p.name.strip().lower() == wanted]
            if len(matches) != 1:
                raise ValueError("%d parameters named '%s' on '%s' (have: %s)"
                                 % (len(matches), parameter_name, device.name,
                                    ", ".join(p.name.strip() for p in params)))
            parameter_index = matches[0]
        if parameter_index < 0 or parameter_index >= len(params):
            raise IndexError("parameter_index %s out of range ('%s' has %d parameters)"
                             % (parameter_index, device.name, len(params)))
        return parameter_index, params[parameter_index]

    def _get_nested_device_parameters(self, track_index, device_index, chain_index=None,
                                      pad_note=None, nested_device_index=0, path=None):
        try:
            device, location, _, _ = self._resolve_nested_device(
                track_index, device_index, chain_index, pad_note, nested_device_index, path)
            return {
                "location": location,
                "device": self._serialize_device(device, nested_device_index, include_params=True, depth=1),
            }
        except Exception as e:
            self.log_message("Error getting nested device parameters: " + str(e))
            raise

    def _set_nested_device_parameter(self, track_index, device_index, value, chain_index=None,
                                     pad_note=None, nested_device_index=0, path=None,
                                     parameter_index=None, parameter_name=None):
        try:
            device, location, _, _ = self._resolve_nested_device(
                track_index, device_index, chain_index, pad_note, nested_device_index, path)
            parameter_index, param = self._pick_parameter(device, parameter_index, parameter_name)
            value = float(value)
            if value < param.min or value > param.max:
                raise ValueError("%s takes %s..%s, got %s" % (param.name.strip(), param.min, param.max, value))
            if getattr(param, "is_quantized", False):
                value = float(round(value))
            old = float(param.value)
            param.value = value
            return {
                "location": location,
                "parameter_index": parameter_index,
                "name": param.name.strip(),
                "old_value": old,
                "value": float(param.value),
                "display": param.str_for_value(param.value),
                "min": float(param.min),
                "max": float(param.max),
            }
        except Exception as e:
            self.log_message("Error setting nested device parameter: " + str(e))
            raise

    # ── Clip automation envelopes ───────────────────────────────────────────────
    # Envelope times are beats from the clip's start; values are in the
    # parameter's own units (param.min..param.max). Live's only envelope writer
    # is insert_step(time, length, value), which draws a flat segment, so ramps
    # are drawn as short steps of `resolution` beats.

    def _automation_clip(self, track_index, clip_index, view="session"):
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index out of range")
        track = self._song.tracks[track_index]
        if view == "arrangement":
            clips = list(track.arrangement_clips)
            if clip_index < 0 or clip_index >= len(clips):
                raise IndexError("Arrangement clip index %s out of range (track '%s' has %d)"
                                 % (clip_index, track.name, len(clips)))
            return track, clips[clip_index]
        if view != "session":
            raise ValueError("view must be 'session' or 'arrangement', got '%s'" % view)
        if clip_index < 0 or clip_index >= len(track.clip_slots):
            raise IndexError("Clip index out of range")
        slot = track.clip_slots[clip_index]
        if not slot.has_clip:
            raise ValueError("No clip in slot %d of track '%s'" % (clip_index, track.name))
        return track, slot.clip

    def _automation_parameter(self, track_index, track, target):
        """Resolve target to (parameter, location). target is either
        {"mixer": "volume"|"panning"|"send", "send_index": n} or
        {"device_index": n, "parameter_name"|"parameter_index": ...} with an
        optional nested address (chain_index or pad_note, nested_device_index,
        path) for a device inside a rack."""
        if not isinstance(target, dict):
            raise ValueError("target must be an object naming a mixer or device parameter")
        mixer = target.get("mixer")
        if mixer is not None:
            if target.get("device_index") is not None:
                raise ValueError("target names both a mixer control and a device; give one")
            md = track.mixer_device
            mixer = str(mixer).lower()
            if mixer == "volume":
                return md.volume, "Mixer > Volume"
            if mixer in ("pan", "panning"):
                return md.panning, "Mixer > Pan"
            if mixer == "send":
                sends = list(md.sends)
                si = target.get("send_index")
                if si is None or si < 0 or si >= len(sends):
                    raise IndexError("send_index %s out of range (track has %d sends)" % (si, len(sends)))
                return sends[si], "Mixer > Send %s" % sends[si].name
            raise ValueError("Unknown mixer target '%s' (volume, panning or send)" % mixer)

        device_index = target.get("device_index")
        if device_index is None:
            raise ValueError("target needs either mixer or device_index")
        if target.get("chain_index") is not None or target.get("pad_note") is not None:
            device, location, _, _ = self._resolve_nested_device(
                track_index, device_index, target.get("chain_index"), target.get("pad_note"),
                target.get("nested_device_index", 0), target.get("path"))
        else:
            _, device = self._track_device(track_index, device_index)
            location = device.name
        _, param = self._pick_parameter(device, target.get("parameter_index"),
                                        target.get("parameter_name"))
        return param, "%s > %s" % (location, param.name.strip())

    def _automation_point_value(self, param, point):
        has_value, has_norm = "value" in point, "normalized" in point
        if has_value == has_norm:
            raise ValueError("Each point needs exactly one of value or normalized")
        if has_value:
            v = float(point["value"])
        else:
            n = float(point["normalized"])
            if n < 0.0 or n > 1.0:
                raise ValueError("normalized must be 0..1, got %s" % n)
            v = float(param.min) + n * (float(param.max) - float(param.min))
        if v < float(param.min) - 1e-9 or v > float(param.max) + 1e-9:
            raise ValueError("%s takes %s..%s, got %s" % (param.name.strip(), param.min, param.max, v))
        return v

    def _write_clip_automation(self, track_index, clip_index, target, points, view="session",
                               curve="linear", resolution=0.0625, clear_existing=True):
        try:
            track, clip = self._automation_clip(track_index, clip_index, view)
            param, location = self._automation_parameter(track_index, track, target)
            if not points:
                raise ValueError("At least one point is required")
            if curve not in ("linear", "step"):
                raise ValueError("curve must be 'linear' or 'step'")
            resolution = max(1.0 / 128.0, float(resolution))
            length = float(clip.length)
            resolved = sorted(
                (float(p.get("time", 0.0)), self._automation_point_value(param, p)) for p in points)
            for t, _ in resolved:
                if t < 0.0 or t > length + 1e-9:
                    raise ValueError("Point time %s is outside the clip (0..%s beats)" % (t, length))
            for (t0, _), (t1, _) in zip(resolved, resolved[1:]):
                if t1 - t0 < 1e-9:
                    raise ValueError("Two points at time %s" % t0)

            envelope = clip.automation_envelope(param)
            if envelope is not None and clear_existing:
                clip.clear_envelope(param)
                envelope = None
            if envelope is None:
                try:
                    envelope = clip.create_automation_envelope(param)
                except Exception as e:
                    raise Exception("Live refused to create an envelope for %s on this %s clip: %s"
                                    % (location, view, e))
            if envelope is None:
                raise Exception("Live refused to create an envelope for %s on this %s clip"
                                % (location, view))

            quantized = bool(getattr(param, "is_quantized", False))
            steps = []
            if resolved[0][0] > 0.0:
                steps.append((0.0, resolved[0][0], resolved[0][1]))
            for (t0, v0), (t1, v1) in zip(resolved, resolved[1:]):
                if curve == "step" or quantized or v0 == v1:
                    steps.append((t0, t1 - t0, v0))
                    continue
                t = t0
                while t < t1 - 1e-9:
                    seg = min(resolution, t1 - t)
                    steps.append((t, seg, v0 + (v1 - v0) * (t - t0) / (t1 - t0)))
                    t += seg
            last_t, last_v = resolved[-1]
            # Hold the last value to the clip end. A step starting at or past
            # the end wraps to beat 0 in Live and overwrites the start.
            if length - last_t > 1e-9:
                steps.append((last_t, length - last_t, last_v))
            if len(steps) > 4096:
                raise ValueError("Envelope would need %d steps; raise resolution" % len(steps))
            for t, seg, v in steps:
                envelope.insert_step(t, seg, float(round(v)) if quantized else v)

            # A parameter moved by hand ignores its envelope until re-enabled.
            if hasattr(param, "re_enable_automation"):
                try:
                    param.re_enable_automation()
                except Exception:
                    pass
            return {
                "location": location,
                "clip_name": clip.name,
                "view": view,
                "points": len(resolved),
                "steps": len(steps),
                "start": resolved[0][0],
                "end": last_t,
                "first_display": param.str_for_value(resolved[0][1]),
                "last_display": param.str_for_value(last_v),
            }
        except Exception as e:
            self.log_message("Error writing clip automation: " + str(e))
            raise

    def _get_clip_automation(self, track_index, clip_index, target, view="session", times=None):
        try:
            track, clip = self._automation_clip(track_index, clip_index, view)
            param, location = self._automation_parameter(track_index, track, target)
            length = float(clip.length)
            envelope = clip.automation_envelope(param)
            result = {"location": location, "clip_name": clip.name, "view": view,
                      "length": length, "min": float(param.min), "max": float(param.max),
                      "has_envelope": envelope is not None}
            if envelope is None:
                if view == "arrangement":
                    result["note"] = ("Live's API does not expose envelopes of Arrangement clips, "
                                      "so has_envelope is always false here; envelopes copied from "
                                      "a Session clip do play")
                return result
            if times is None:
                times = [length * i / 8.0 for i in range(8)] + [max(0.0, length - 1e-3)]
            samples = []
            for t in times:
                # value_at_time(0) returns the loop-end value (Live treats the
                # clip start as the loop wrap point), so read just after it.
                v = float(envelope.value_at_time(max(float(t), 1e-4)))
                samples.append({"time": float(t), "value": v, "display": param.str_for_value(v)})
            result["samples"] = samples
            return result
        except Exception as e:
            self.log_message("Error reading clip automation: " + str(e))
            raise

    def _clear_clip_automation(self, track_index, clip_index, target=None, all_parameters=False,
                               view="session"):
        try:
            track, clip = self._automation_clip(track_index, clip_index, view)
            if (target is None) == (not all_parameters):
                raise ValueError("Give either target or all_parameters=true")
            if all_parameters:
                clip.clear_all_envelopes()
                return {"cleared": "all", "clip_name": clip.name, "view": view}
            param, location = self._automation_parameter(track_index, track, target)
            clip.clear_envelope(param)
            return {"cleared": location, "clip_name": clip.name, "view": view}
        except Exception as e:
            self.log_message("Error clearing clip automation: " + str(e))
            raise

    # ── Arrangement building ────────────────────────────────────────────────────
    # Tools speak in bars the way Live's ruler does: bar 1 starts at beat 0,
    # and a bar range is inclusive (bars 17-32 = 16 bars). Beats per bar come
    # from the song's time signature (4/4 -> 4, 6/8 -> 3).

    _EPS = 1e-6

    def _beats_per_bar(self):
        return float(self._song.signature_numerator) * 4.0 / float(self._song.signature_denominator)

    def _bar_range(self, start_bar, end_bar):
        """(start_beat, end_beat) for an inclusive 1-based bar range."""
        start_bar, end_bar = float(start_bar), float(end_bar)
        if start_bar < 1:
            raise ValueError("Bars start at 1, got start_bar=%s" % start_bar)
        if end_bar < start_bar:
            raise ValueError("end_bar %s is before start_bar %s" % (end_bar, start_bar))
        bpb = self._beats_per_bar()
        return (start_bar - 1.0) * bpb, end_bar * bpb

    def _bar_of(self, beat):
        return float(beat) / self._beats_per_bar() + 1.0

    def _plan_fill(self, track_index, clip_index, start_bar, end_bar, replace):
        """Validate one fill without touching the set."""
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index %s out of range" % track_index)
        track = self._song.tracks[track_index]
        if clip_index < 0 or clip_index >= len(track.clip_slots):
            raise IndexError("Clip slot %s out of range on track '%s'" % (clip_index, track.name))
        slot = track.clip_slots[clip_index]
        if not slot.has_clip:
            raise ValueError("No clip in slot %d of track '%s'" % (clip_index, track.name))
        clip = slot.clip
        start, end = self._bar_range(start_bar, end_bar)
        length = float(clip.length)
        repeats = (end - start) / length
        if abs(repeats - round(repeats)) > 1e-4 or round(repeats) < 1:
            raise ValueError(
                "Track '%s': bars %s-%s are %g beats but clip '%s' is %g beats long, "
                "which is not a whole number of repeats" % (
                    track.name, start_bar, end_bar, end - start, clip.name, length))
        in_the_way = [c for c in track.arrangement_clips
                      if c.start_time < end - self._EPS and c.end_time > start + self._EPS]
        if in_the_way and not replace:
            raise ValueError("Track '%s' already has clips in bars %s-%s: %s; pass replace=true "
                             "to remove clips that lie entirely inside the range" % (
                                 track.name, start_bar, end_bar,
                                 ", ".join("'%s' bars %g-%g" % (c.name, self._bar_of(c.start_time),
                                                                self._bar_of(c.end_time) - 1)
                                           for c in in_the_way)))
        partial = [c for c in in_the_way
                   if c.start_time < start - self._EPS or c.end_time > end + self._EPS]
        if partial:
            raise ValueError("Track '%s': clip(s) %s stick out of bars %s-%s, so replacing would "
                             "delete material outside the range; refusing" % (
                                 track.name, ", ".join("'%s'" % c.name for c in partial),
                                 start_bar, end_bar))
        return {"track": track, "clip": clip, "start": start, "length": length,
                "repeats": int(round(repeats)), "remove": in_the_way}

    def _do_fill(self, plan):
        track, clip = plan["track"], plan["clip"]
        for old in plan["remove"]:
            track.delete_clip(old)
        positions = []
        for i in range(plan["repeats"]):
            t = plan["start"] + i * plan["length"]
            track.duplicate_clip_to_arrangement(clip, t)
            positions.append(t)
        return {"track_name": track.name, "clip_name": clip.name, "copies": len(positions),
                "start_bars": [self._bar_of(t) for t in positions],
                "replaced": len(plan["remove"])}

    def _fill_arrangement(self, track_index, clip_index, start_bar, end_bar, replace=False):
        try:
            return self._do_fill(self._plan_fill(track_index, clip_index, start_bar, end_bar, replace))
        except Exception as e:
            self.log_message("Error filling arrangement: " + str(e))
            raise

    def _fill_arrangement_section(self, start_bar, end_bar, placements, replace=False):
        """Place several Session clips over one bar range. Every placement is
        validated before any is made, so a bad entry changes nothing."""
        try:
            if not placements:
                raise ValueError("placements is empty")
            tracks = [p.get("track_index") for p in placements]
            if len(set(tracks)) != len(tracks):
                raise ValueError("Each track may appear once per section, got tracks %s" % tracks)
            plans = [self._plan_fill(p.get("track_index"), p.get("clip_index"),
                                     start_bar, end_bar, replace) for p in placements]
            return {"start_bar": start_bar, "end_bar": end_bar,
                    "placed": [self._do_fill(plan) for plan in plans]}
        except Exception as e:
            self.log_message("Error filling arrangement section: " + str(e))
            raise

    def _set_arrangement_loop(self, start_bar, end_bar, enabled=True):
        try:
            start, end = self._bar_range(start_bar, end_bar)
            self._song.loop_start = start
            self._song.loop_length = end - start
            self._song.loop = bool(enabled)
            return {"loop": bool(self._song.loop),
                    "start_bar": self._bar_of(self._song.loop_start),
                    "end_bar": self._bar_of(self._song.loop_start + self._song.loop_length) - 1,
                    "loop_start": float(self._song.loop_start),
                    "loop_length": float(self._song.loop_length)}
        except Exception as e:
            self.log_message("Error setting arrangement loop: " + str(e))
            raise

    def _get_locators(self):
        return {"beats_per_bar": self._beats_per_bar(),
                "locators": [{"index": i, "name": str(c.name), "time": float(c.time),
                              "bar": self._bar_of(c.time)}
                             for i, c in enumerate(self._song.cue_points)]}

    def _get_arrangement_layout(self, track_indexes=None):
        """Per-track arrangement clips in bars, with gaps and overlaps."""
        try:
            song = self._song
            indexes = range(len(song.tracks)) if track_indexes is None else track_indexes
            tracks = []
            for ti in indexes:
                if ti < 0 or ti >= len(song.tracks):
                    raise IndexError("Track index %s out of range" % ti)
                track = song.tracks[ti]
                clips = sorted(track.arrangement_clips, key=lambda c: c.start_time)
                entries, gaps, overlaps = [], [], []
                for i, c in enumerate(clips):
                    entries.append({"index": i, "name": c.name,
                                    "start_bar": self._bar_of(c.start_time),
                                    "end_bar": self._bar_of(c.end_time) - 1,
                                    "start_time": float(c.start_time), "end_time": float(c.end_time)})
                for a, b in zip(clips, clips[1:]):
                    if b.start_time > a.end_time + self._EPS:
                        gaps.append({"from_bar": self._bar_of(a.end_time),
                                     "to_bar": self._bar_of(b.start_time) - 1})
                    elif b.start_time < a.end_time - self._EPS:
                        overlaps.append({"clips": [a.name, b.name],
                                         "from_bar": self._bar_of(b.start_time),
                                         "to_bar": self._bar_of(min(a.end_time, b.end_time)) - 1})
                tracks.append({"index": ti, "name": track.name, "clips": entries,
                               "gaps": gaps, "overlaps": overlaps})
            return {"signature": "%d/%d" % (song.signature_numerator, song.signature_denominator),
                    "beats_per_bar": self._beats_per_bar(),
                    "loop": {"enabled": bool(song.loop), "start_bar": self._bar_of(song.loop_start),
                             "end_bar": self._bar_of(song.loop_start + song.loop_length) - 1},
                    "locators": self._get_locators()["locators"],
                    "tracks": tracks}
        except Exception as e:
            self.log_message("Error reading arrangement layout: " + str(e))
            raise

    # Locators: Song.set_or_delete_cue() toggles a cue at the playhead, and
    # Live applies a playhead move only after the current callback returns.
    # So the server sequences these primitives as separate commands:
    # set_current_song_time -> toggle_cue_at_playhead -> rename_locator.

    def _toggle_cue_at_playhead(self):
        if self._safe_song_property("is_playing", bool, False):
            raise ValueError("Stop playback first: Live would place the locator at the moving playhead")
        self._song.set_or_delete_cue()
        return {"playhead": float(self._song.current_song_time)}

    def _rename_locator(self, time_val, name):
        cue = next((c for c in self._song.cue_points if abs(c.time - float(time_val)) < 0.01), None)
        if cue is None:
            raise ValueError("No locator at beat %s" % time_val)
        cue.name = str(name)
        return {"name": str(cue.name), "time": float(cue.time), "bar": self._bar_of(cue.time)}

    # ── In-place note editing ───────────────────────────────────────────────────

    def _midi_clip(self, track_index, clip_index, view="session"):
        track, clip = self._automation_clip(track_index, clip_index, view)
        if not getattr(clip, "is_midi_clip", False):
            raise ValueError("Clip '%s' is not a MIDI clip" % clip.name)
        return track, clip

    def _select_notes(self, clip, selection):
        """Notes matching selection: {"note_ids": [...]} or a range of any of
        pitch_min/pitch_max (inclusive) and time_min/time_max (beats, start
        time in [time_min, time_max)). Exactly one of the two forms."""
        if not isinstance(selection, dict) or not selection:
            raise ValueError("selection is required: note_ids, or a pitch/time range")
        # Keep Live's own note vector: apply_note_modifications accepts only that
        # object (not a list), and edits made to its notes while iterating it.
        notes = clip.get_notes_extended(0, 128, 0.0, 1e6)
        ids = selection.get("note_ids")
        range_keys = [k for k in ("pitch_min", "pitch_max", "time_min", "time_max") if k in selection]
        if (ids is None) == (not range_keys):
            raise ValueError("Give either note_ids or a pitch/time range, not both or neither")
        if ids is not None:
            wanted = set(int(i) for i in ids)
            picked = [n for n in notes if n.note_id in wanted]
            missing = wanted - set(n.note_id for n in picked)
            if missing:
                raise ValueError("No notes with id(s) %s in clip '%s'" % (sorted(missing), clip.name))
            return notes, picked
        lo_p, hi_p = int(selection.get("pitch_min", 0)), int(selection.get("pitch_max", 127))
        lo_t = float(selection.get("time_min", -1e6))
        hi_t = float(selection.get("time_max", 1e6))
        return notes, [n for n in notes if lo_p <= n.pitch <= hi_p and lo_t <= n.start_time < hi_t]

    def _note_dict(self, n):
        return {"note_id": int(n.note_id), "pitch": int(n.pitch), "start_time": float(n.start_time),
                "duration": float(n.duration), "velocity": float(n.velocity), "mute": bool(n.mute)}

    def _modify_notes(self, track_index, clip_index, selection, changes, view="session"):
        try:
            _, clip = self._midi_clip(track_index, clip_index, view)
            if not changes:
                raise ValueError("changes is empty")
            for a, b in (("pitch", "transpose"), ("velocity", "velocity_delta"), ("start_time", "shift")):
                if a in changes and b in changes:
                    raise ValueError("Give %s or %s, not both" % (a, b))
            unknown = set(changes) - {"pitch", "transpose", "velocity", "velocity_delta",
                                      "start_time", "shift", "duration", "mute"}
            if unknown:
                raise ValueError("Unknown change(s): %s" % ", ".join(sorted(unknown)))
            all_notes, picked = self._select_notes(clip, selection)
            if not picked:
                raise ValueError("Selection matched no notes in clip '%s'" % clip.name)

            # Compute and validate every result before touching any note.
            planned = []
            for n in picked:
                p = int(changes["pitch"]) if "pitch" in changes else n.pitch + int(changes.get("transpose", 0))
                v = float(changes["velocity"]) if "velocity" in changes \
                    else n.velocity + float(changes.get("velocity_delta", 0))
                s = float(changes["start_time"]) if "start_time" in changes \
                    else n.start_time + float(changes.get("shift", 0.0))
                d = float(changes.get("duration", n.duration))
                m = bool(changes.get("mute", n.mute))
                if not 0 <= p <= 127:
                    raise ValueError("Note %d would get pitch %d (0-127)" % (n.note_id, p))
                if not 1 <= v <= 127:
                    raise ValueError("Note %d would get velocity %g (1-127)" % (n.note_id, v))
                if s < 0:
                    raise ValueError("Note %d would start at beat %g, before the clip" % (n.note_id, s))
                if d <= 0:
                    raise ValueError("Note %d would get duration %g" % (n.note_id, d))
                planned.append((n, p, v, s, d, m))
            for n, p, v, s, d, m in planned:
                n.pitch, n.velocity, n.start_time, n.duration, n.mute = p, v, s, d, m
            clip.apply_note_modifications(all_notes)
            ids = set(n.note_id for n in picked)
            after = [self._note_dict(n) for n in clip.get_notes_extended(0, 128, 0.0, 1e6)
                     if n.note_id in ids]
            return {"clip_name": clip.name, "modified": len(picked), "notes": after}
        except Exception as e:
            self.log_message("Error modifying notes: " + str(e))
            raise

    def _delete_notes(self, track_index, clip_index, selection, view="session"):
        try:
            _, clip = self._midi_clip(track_index, clip_index, view)
            _, picked = self._select_notes(clip, selection)
            if not picked:
                raise ValueError("Selection matched no notes in clip '%s'" % clip.name)
            deleted = [self._note_dict(n) for n in picked]
            clip.remove_notes_by_id([n.note_id for n in picked])
            return {"clip_name": clip.name, "deleted": len(deleted), "notes": deleted,
                    "remaining": len(clip.get_notes_extended(0, 128, 0.0, 1e6))}
        except Exception as e:
            self.log_message("Error deleting notes: " + str(e))
            raise

    # ── Groove pool ─────────────────────────────────────────────────────────────

    def _grooves(self):
        pool = getattr(self._song, "groove_pool", None)
        if pool is None:
            raise Exception("This Live version doesn't expose the groove pool (needs Live 11+)")
        return list(pool.grooves)

    def _groove_info(self, index, g):
        return {"index": index, "name": str(g.name),
                "timing": float(g.timing_amount), "random": float(g.random_amount),
                "velocity": float(g.velocity_amount), "quantize": float(g.quantization_amount)}

    def _get_groove_pool(self):
        return {"global_amount": float(self._song.groove_amount),
                "grooves": [self._groove_info(i, g) for i, g in enumerate(self._grooves())]}

    def _find_groove_item(self, name):
        """A .agr item by name (with or without .agr) under Core Library >
        Grooves or User Library > Grooves, searched a few folders deep."""
        wanted = str(name).strip().lower()
        if not wanted.endswith(".agr"):
            wanted += ".agr"
        browser = self.application().browser
        parents = []
        packs = getattr(browser, "packs", None)
        if packs is not None:
            parents += [p for p in packs.children if str(p.name).lower() == "core library"]
        user = getattr(browser, "user_library", None)
        if user is not None:
            parents.append(user)
        roots = [c for parent in parents for c in parent.children if str(c.name).lower() == "grooves"]

        def walk(item, depth):
            for child in item.children:
                if str(child.name).strip().lower() == wanted:
                    return child
            if depth < 4:
                for child in item.children:
                    if getattr(child, "is_folder", False):
                        hit = walk(child, depth + 1)
                        if hit is not None:
                            return hit
            return None

        for root in roots:
            hit = walk(root, 0)
            if hit is not None:
                return hit
        return None

    def _load_groove(self, uri=None, name=None):
        """Add a groove from Live's browser to the Groove Pool. Reuses one
        already in the pool with the same name."""
        try:
            if (uri is None) == (name is None):
                raise ValueError("Give exactly one of uri or name")
            item = (self._find_browser_item_by_uri(self.application().browser, uri) if uri
                    else self._find_groove_item(name))
            if item is None:
                raise ValueError("Groove %s not found in the browser" % (uri or name))
            label = str(item.name)[:-4] if str(item.name).lower().endswith(".agr") else str(item.name)
            grooves = self._grooves()
            existing = next((i for i, g in enumerate(grooves) if g.name == label), None)
            if existing is not None:
                return {"groove_index": existing, "name": label, "loaded": False,
                        "pool": [g.name for g in grooves]}
            before = len(grooves)
            self.application().browser.load_item(item)
            grooves = self._grooves()
            if len(grooves) != before + 1:
                raise Exception("Loading '%s' did not add a groove to the pool (pool: %s)"
                                % (item.name, [g.name for g in grooves]))
            return {"groove_index": before, "name": grooves[before].name, "loaded": True,
                    "pool": [g.name for g in grooves]}
        except Exception as e:
            self.log_message("Error loading groove: " + str(e))
            raise

    def _assign_groove(self, track_index, clip_index, groove_index):
        # Live's API only accepts a pool groove here; clip.groove = None is
        # rejected, so a clip's groove cannot be cleared from a Remote Script.
        try:
            _, clip = self._automation_clip(track_index, clip_index, "session")
            grooves = self._grooves()
            if groove_index is None or groove_index < 0 or groove_index >= len(grooves):
                raise IndexError("groove_index %s out of range (pool has %d)" % (groove_index, len(grooves)))
            clip.groove = grooves[groove_index]
            return {"clip_name": clip.name, "groove": str(clip.groove.name)}
        except Exception as e:
            self.log_message("Error assigning groove: " + str(e))
            raise

    def _set_groove_amount(self, amount):
        amount = float(amount)
        if not 0.0 <= amount <= 1.3:
            raise ValueError("Global groove amount is 0..1.3 (0-130%%), got %s" % amount)
        self._song.groove_amount = amount
        return {"global_amount": float(self._song.groove_amount)}

    # Live's API rejects clip.groove = None, so "no groove" is a pool groove
    # with every amount at 0. It is made once per Set from Live's stock
    # "Quantize 16" and renamed so nothing else shares (and changes) it.
    NEUTRAL_GROOVE = "AbletonMCP No Groove"
    _NEUTRAL_SOURCE = "Quantize 16"

    def _is_neutral(self, g):
        return all(float(getattr(g, a)) == 0.0 for a in
                   ("timing_amount", "random_amount", "velocity_amount", "quantization_amount"))

    def _neutral_groove(self):
        grooves = self._grooves()
        for g in grooves:
            # Fallback name if this Live version refuses the rename below.
            if g.name == self.NEUTRAL_GROOVE or (g.name == self._NEUTRAL_SOURCE and self._is_neutral(g)):
                return g
        item = self._find_groove_item(self._NEUTRAL_SOURCE)
        if item is None:
            raise Exception("Live's '%s' groove was not found in Core Library > Grooves"
                            % self._NEUTRAL_SOURCE)
        before = len(grooves)
        self.application().browser.load_item(item)
        grooves = self._grooves()
        if len(grooves) != before + 1:
            raise Exception("Loading '%s' did not add a new groove to the pool" % self._NEUTRAL_SOURCE)
        g = grooves[before]
        for attr in ("timing_amount", "random_amount", "velocity_amount", "quantization_amount"):
            setattr(g, attr, 0.0)
        if not self._is_neutral(g):
            raise Exception("Could not zero the amounts of '%s'" % g.name)
        try:
            g.name = self.NEUTRAL_GROOVE
        except Exception as e:
            self.log_message("Groove rename refused, keeping '%s': %s" % (g.name, e))
        return g

    def _clear_clip_groove(self, track_index, clip_index):
        try:
            _, clip = self._automation_clip(track_index, clip_index, "session")
            g = self._neutral_groove()
            if not self._is_neutral(g):
                raise Exception("'%s' no longer has all amounts at 0; reset it with "
                                "set_groove_params" % g.name)
            clip.groove = g
            return {"clip_name": clip.name, "groove": str(clip.groove.name)}
        except Exception as e:
            self.log_message("Error clearing clip groove: " + str(e))
            raise

    def _set_groove_params(self, groove_index, timing=None, random=None, velocity=None, quantize=None):
        grooves = self._grooves()
        if groove_index < 0 or groove_index >= len(grooves):
            raise IndexError("groove_index %s out of range (pool has %d)" % (groove_index, len(grooves)))
        g = grooves[groove_index]
        # Same units get_groove_pool reports; Live rejects out-of-range values itself.
        for value, attr in ((timing, "timing_amount"), (random, "random_amount"),
                            (velocity, "velocity_amount"), (quantize, "quantization_amount")):
            if value is not None:
                setattr(g, attr, float(value))
        return self._groove_info(groove_index, g)

    # ── Passive human-UI listeners ──────────────────────────────────────────────

    def _enqueue_passive(self, event_type, detail=None, track_index=None, clip_index=None):
        """Append a coarse human-UI event (capped FIFO)."""
        evt = {
            "type": event_type,
            "ts": time.time(),
            "track_index": track_index,
            "clip_index": clip_index,
            "detail": detail if detail is not None else {},
        }
        with self._passive_lock:
            self._passive_events.append(evt)
            if len(self._passive_events) > self._passive_max:
                self._passive_events = self._passive_events[-self._passive_max:]

    def _drain_passive_events(self):
        """Return and clear the passive event queue (called by MCP poller)."""
        with self._passive_lock:
            events = list(self._passive_events)
            self._passive_events = []
        return {"events": events, "count": len(events)}

    def _safe_add_listener(self, obj, add_name, callback):
        try:
            if obj is not None and hasattr(obj, add_name):
                getattr(obj, add_name)(callback)
                return True
        except Exception as e:
            self.log_message("add listener %s failed: %s" % (add_name, str(e)))
        return False

    def _safe_remove_listener(self, obj, remove_name, callback):
        try:
            if obj is not None and hasattr(obj, remove_name):
                getattr(obj, remove_name)(callback)
        except Exception:
            pass

    def _setup_passive_listeners(self):
        """Register high-signal LOM listeners for Mode C / assisted human edits."""
        song = self._song

        def on_tempo():
            try:
                self._enqueue_passive("tempo_changed", {"tempo": float(song.tempo)})
            except Exception:
                self._enqueue_passive("tempo_changed")

        def on_sig_num():
            try:
                self._enqueue_passive(
                    "time_signature_changed",
                    {
                        "signature_numerator": int(song.signature_numerator),
                        "signature_denominator": int(song.signature_denominator),
                    },
                )
            except Exception:
                self._enqueue_passive("time_signature_changed")

        def on_sig_den():
            on_sig_num()

        def on_is_playing():
            try:
                self._enqueue_passive(
                    "playback_changed",
                    {"is_playing": bool(song.is_playing)},
                )
            except Exception:
                self._enqueue_passive("playback_changed")

        def on_tracks():
            count = len(song.tracks)
            previous = getattr(self, "_passive_track_count", None)
            self._passive_track_count = count
            detail = {"track_count": count}
            if previous is not None:
                detail["previous_count"] = previous
                detail["removed"] = count < previous
                detail["added"] = count > previous
            self._enqueue_passive("tracks_changed", detail)
            try:
                self._rebind_track_listeners()
            except Exception as e:
                self.log_message("rebind track listeners failed: " + str(e))

        self._safe_add_listener(song, "add_tempo_listener", on_tempo)
        self._safe_add_listener(song, "add_signature_numerator_listener", on_sig_num)
        self._safe_add_listener(song, "add_signature_denominator_listener", on_sig_den)
        self._safe_add_listener(song, "add_is_playing_listener", on_is_playing)
        self._safe_add_listener(song, "add_tracks_listener", on_tracks)

        self._song_passive_callbacks = [
            ("tempo_listener", on_tempo),
            ("signature_numerator_listener", on_sig_num),
            ("signature_denominator_listener", on_sig_den),
            ("is_playing_listener", on_is_playing),
            ("tracks_listener", on_tracks),
        ]

        self._rebind_track_listeners()
        self.log_message("Passive LOM listeners registered")

    def _teardown_passive_listeners(self):
        song = getattr(self, "_song", None)
        for suffix, cb in getattr(self, "_song_passive_callbacks", []):
            self._safe_remove_listener(song, "remove_" + suffix, cb)
        self._clear_track_listeners()

    def _clear_track_listeners(self):
        for track, bindings in getattr(self, "_passive_track_bindings", []):
            for add_name, callback in bindings:
                remove_name = "remove_" + add_name[len("add_"):]
                target = getattr(callback, "_passive_target", None)
                if target is not None:
                    self._safe_remove_listener(target, remove_name, callback)
                else:
                    self._safe_remove_listener(track, remove_name, callback)
        self._passive_track_bindings = []

    def _rebind_track_listeners(self):
        self._clear_track_listeners()
        song = self._song
        for track_index, track in enumerate(song.tracks):
            bindings = []

            def make_track_cb(kind, t_index):
                def _cb():
                    detail = {}
                    try:
                        t = song.tracks[t_index]
                        if kind == "name_changed":
                            detail["name"] = t.name
                        elif kind == "mute_changed":
                            detail["mute"] = bool(t.mute)
                        elif kind == "solo_changed":
                            detail["solo"] = bool(t.solo)
                        elif kind == "arm_changed":
                            detail["arm"] = self._safe_arm(t)
                        elif kind == "devices_changed":
                            detail["device_count"] = len(t.devices)
                        elif kind == "volume_changed":
                            detail["volume"] = float(t.mixer_device.volume.value)
                        elif kind == "panning_changed":
                            detail["panning"] = float(t.mixer_device.panning.value)
                    except Exception:
                        pass
                    self._enqueue_passive(kind, detail, track_index=t_index)
                return _cb

            pairs = [
                ("add_name_listener", "name_changed"),
                ("add_mute_listener", "mute_changed"),
                ("add_solo_listener", "solo_changed"),
                ("add_arm_listener", "arm_changed"),
                ("add_devices_listener", "devices_changed"),
            ]
            for add_name, kind in pairs:
                cb = make_track_cb(kind, track_index)
                if self._safe_add_listener(track, add_name, cb):
                    bindings.append((add_name, cb))

            try:
                mixer = track.mixer_device
                vol_cb = make_track_cb("volume_changed", track_index)
                vol_cb._passive_target = mixer.volume
                if self._safe_add_listener(mixer.volume, "add_value_listener", vol_cb):
                    bindings.append(("add_value_listener", vol_cb))
                pan_cb = make_track_cb("panning_changed", track_index)
                pan_cb._passive_target = mixer.panning
                if self._safe_add_listener(mixer.panning, "add_value_listener", pan_cb):
                    bindings.append(("add_value_listener", pan_cb))
            except Exception as e:
                self.log_message("mixer listeners failed on track %d: %s" % (track_index, str(e)))

            try:
                for clip_index, slot in enumerate(track.clip_slots):
                    def make_slot_cb(t_index, c_index):
                        def _cb():
                            has = False
                            try:
                                has = bool(song.tracks[t_index].clip_slots[c_index].has_clip)
                            except Exception:
                                pass
                            self._enqueue_passive(
                                "clip_slot_changed",
                                {"has_clip": has},
                                track_index=t_index,
                                clip_index=c_index,
                            )
                            try:
                                self._bind_clip_listeners(t_index, c_index)
                            except Exception:
                                pass
                        return _cb

                    slot_cb = make_slot_cb(track_index, clip_index)
                    slot_cb._passive_target = slot
                    if self._safe_add_listener(slot, "add_has_clip_listener", slot_cb):
                        bindings.append(("add_has_clip_listener", slot_cb))
                    if slot.has_clip:
                        self._bind_clip_listeners(track_index, clip_index, bindings)
            except Exception as e:
                self.log_message("clip slot listeners failed on track %d: %s" % (track_index, str(e)))

            self._passive_track_bindings.append((track, bindings))

    def _bind_clip_listeners(self, track_index, clip_index, bindings=None):
        try:
            track = self._song.tracks[track_index]
            slot = track.clip_slots[clip_index]
            if not slot.has_clip:
                return
            clip = slot.clip

            def on_name():
                name = ""
                try:
                    name = clip.name
                except Exception:
                    pass
                self._enqueue_passive(
                    "clip_name_changed",
                    {"name": name},
                    track_index=track_index,
                    clip_index=clip_index,
                )

            def on_notes():
                self._enqueue_passive(
                    "clip_notes_changed",
                    {},
                    track_index=track_index,
                    clip_index=clip_index,
                )

            def on_playing():
                playing = False
                try:
                    playing = bool(clip.is_playing)
                except Exception:
                    pass
                self._enqueue_passive(
                    "clip_playing_changed",
                    {"is_playing": playing},
                    track_index=track_index,
                    clip_index=clip_index,
                )

            for add_name, cb in [
                ("add_name_listener", on_name),
                ("add_notes_listener", on_notes),
                ("add_playing_status_listener", on_playing),
            ]:
                cb._passive_target = clip
                if self._safe_add_listener(clip, add_name, cb):
                    if bindings is not None:
                        bindings.append((add_name, cb))
        except Exception as e:
            self.log_message(
                "bind clip listeners %d/%d failed: %s"
                % (track_index, clip_index, str(e))
            )

    # ── Dataset / state snapshot helpers ──────────────────────────────────────

    def _safe_attr(self, obj, attr, cast=None, default=None):
        try:
            val = getattr(obj, attr)
            if callable(val):
                return default
            if cast is not None:
                return cast(val)
            return val
        except Exception:
            return default

    def _notes_from_clip(self, clip):
        """Extract MIDI notes from a clip (incl. MPE/expression when available)."""
        notes = []
        if not clip or not getattr(clip, "is_midi_clip", False):
            return notes

        if hasattr(clip, "get_notes_extended"):
            try:
                raw = clip.get_notes_extended(0, 128, 0.0, float(clip.length) + 1.0)
                for n in raw:
                    entry = {
                        "pitch": int(getattr(n, "pitch", 0)),
                        "start_time": float(getattr(n, "start_time", 0.0)),
                        "duration": float(getattr(n, "duration", 0.0)),
                        "velocity": float(getattr(n, "velocity", 0)),
                        "mute": bool(getattr(n, "mute", False)),
                    }
                    for opt, caster in [
                        ("probability", float),
                        ("velocity_deviation", float),
                        ("release_velocity", float),
                        ("note_id", int),
                    ]:
                        if hasattr(n, opt):
                            try:
                                entry[opt] = caster(getattr(n, opt))
                            except Exception:
                                pass
                    for opt in ("pitch_bend_range", "pressure", "timbre", "slide"):
                        if hasattr(n, opt):
                            try:
                                entry[opt] = float(getattr(n, opt))
                            except Exception:
                                pass
                    notes.append(entry)
                return notes
            except Exception as e:
                self.log_message("get_notes_extended failed, falling back: " + str(e))

        if hasattr(clip, "get_notes"):
            try:
                raw = clip.get_notes(0.0, 0, float(clip.length) + 1.0, 128)
                for n in raw:
                    notes.append({
                        "pitch": int(n[0]),
                        "start_time": float(n[1]),
                        "duration": float(n[2]),
                        "velocity": float(n[3]),
                        "mute": bool(n[4]) if len(n) > 4 else False,
                    })
            except Exception as e:
                self.log_message("get_notes failed: " + str(e))
        return notes

    def _warp_markers_from_clip(self, clip):
        markers = []
        try:
            raw = getattr(clip, "warp_markers", None)
            if not raw:
                return markers
            for m in raw:
                markers.append({
                    "beat_time": float(getattr(m, "beat_time", getattr(m, "time", 0.0))),
                    "sample_time": float(
                        getattr(m, "sample_time", getattr(m, "time", 0.0))
                    ),
                })
        except Exception as e:
            self.log_message("warp_markers read failed: " + str(e))
        return markers

    def _automated_params_for_device(self, device):
        automated = []
        try:
            for param in device.parameters:
                is_auto = False
                try:
                    if hasattr(param, "automation_state"):
                        is_auto = int(param.automation_state) != 0
                    elif hasattr(param, "is_automated"):
                        is_auto = bool(param.is_automated)
                except Exception:
                    continue
                if is_auto:
                    automated.append(param.name)
        except Exception:
            pass
        return automated

    # Racks nest, and a pathological project could nest deeply. Cap the walk so
    # a snapshot can never blow the stack or the payload size.
    _MAX_CHAIN_DEPTH = 4

    def _serialize_device(self, device, device_index, include_params=True, depth=0,
                          include_chains=True):
        info = {
            "index": device_index,
            "name": device.name,
            "class_name": device.class_name,
            "type": self._get_device_type(device),
        }
        automated = self._automated_params_for_device(device)
        if automated:
            info["automated_parameters"] = automated
            info["automation_enabled"] = True
        else:
            info["automation_enabled"] = False

        if include_params:
            params = []
            try:
                for p_index, param in enumerate(device.parameters):
                    try:
                        entry = {
                            "index": p_index,
                            "name": param.name,
                            "value": float(param.value),
                            "min": float(param.min),
                            "max": float(param.max),
                            "is_enabled": bool(getattr(param, "is_enabled", True)),
                            "is_quantized": bool(getattr(param, "is_quantized", False)),
                        }
                        # What Live displays ("2.40 s", "-6.0 dB"): many params
                        # store 0..1 internally, so this is the readable value.
                        try:
                            entry["value_string"] = str(param.str_for_value(param.value))
                        except Exception:
                            if hasattr(param, "value_string"):
                                entry["value_string"] = str(param.value_string)
                        if hasattr(param, "automation_state"):
                            try:
                                entry["automation_state"] = int(param.automation_state)
                            except Exception:
                                pass
                        params.append(entry)
                    except Exception:
                        continue
            except Exception as e:
                self.log_message("Error reading device parameters: " + str(e))
            info["parameters"] = params

        # Devices inside a rack carry the actual sound design: a drum rack's
        # nested Operator, an instrument rack's filter. Without this walk a rack
        # contributes only its 8 macros and the timbral state is invisible.
        if getattr(device, "can_have_chains", False):
            if not include_chains:
                # A drum kit's full chain dump runs to hundreds of KB.
                info["chain_count"] = len(getattr(device, "chains", []))
            elif depth >= self._MAX_CHAIN_DEPTH:
                info["chains_truncated"] = True
            else:
                info["chains"] = self._serialize_chains(
                    device, include_params=include_params, depth=depth
                )
        return info

    def _serialize_chains(self, rack, include_params=True, depth=0):
        chains = []
        try:
            chain_lists = [("chains", getattr(rack, "chains", []))]
            returns = getattr(rack, "return_chains", None)
            if returns:
                chain_lists.append(("return_chains", returns))

            for kind, chain_list in chain_lists:
                for chain_index, chain in enumerate(chain_list):
                    entry = {
                        "index": chain_index,
                        "kind": kind,
                        "chain_name": self._safe_attr(chain, "name", str, ""),
                        "mute": bool(self._safe_attr(chain, "mute", bool, False)),
                        "solo": bool(self._safe_attr(chain, "solo", bool, False)),
                    }
                    try:
                        mixer = chain.mixer_device
                        entry["volume"] = float(mixer.volume.value)
                        entry["panning"] = float(mixer.panning.value)
                    except Exception:
                        pass

                    # Drum racks expose the pad's note, which is what ties a
                    # nested device back to the kick/snare/hat it voices.
                    note = self._safe_attr(chain, "out_note", int, None)
                    if note is not None:
                        entry["out_note"] = note

                    nested = []
                    try:
                        for d_i, dev in enumerate(chain.devices):
                            nested.append(
                                self._serialize_device(
                                    dev,
                                    d_i,
                                    include_params=include_params,
                                    depth=depth + 1,
                                )
                            )
                    except Exception as e:
                        self.log_message("Error reading chain devices: " + str(e))
                    entry["devices"] = nested
                    chains.append(entry)
        except Exception as e:
            self.log_message("Error serializing rack chains: " + str(e))
        return chains

    def _serialize_clip_common(self, clip):
        info = {
            "looping": bool(self._safe_attr(clip, "looping", bool, False)),
            "loop_start": self._safe_attr(clip, "loop_start", float, None),
            "loop_end": self._safe_attr(clip, "loop_end", float, None),
            "warping": bool(self._safe_attr(clip, "warping", bool, False)),
            "warp_mode": self._safe_attr(clip, "warp_mode", int, None),
            "gain": self._safe_attr(clip, "gain", float, None),
            "pitch_coarse": self._safe_attr(clip, "pitch_coarse", int, None),
            "pitch_fine": self._safe_attr(clip, "pitch_fine", int, None),
            "launch_mode": self._safe_attr(clip, "launch_mode", int, None),
        }
        for attr in ("file_path", "file_path_relative"):
            path = self._safe_attr(clip, attr, str, None)
            if path:
                info["file_path"] = path
                break
        markers = self._warp_markers_from_clip(clip)
        if markers:
            info["warp_markers"] = markers
            info["warp_marker_count"] = len(markers)
        return dict((k, v) for k, v in info.items() if v is not None)

    def _serialize_session_clip(self, clip, include_notes=True):
        info = {
            "name": clip.name,
            "length": float(clip.length),
            "is_playing": bool(clip.is_playing),
            "is_recording": bool(getattr(clip, "is_recording", False)),
            "is_midi_clip": bool(getattr(clip, "is_midi_clip", False)),
            "is_audio_clip": bool(getattr(clip, "is_audio_clip", False)),
            "color": int(getattr(clip, "color", 0)),
        }
        info.update(self._serialize_clip_common(clip))
        if include_notes and info["is_midi_clip"]:
            info["notes"] = self._notes_from_clip(clip)
            info["note_count"] = len(info["notes"])
        return info

    def _serialize_arrangement_clip(self, clip, include_notes=True):
        info = {
            "name": clip.name,
            "start_time": float(clip.start_time),
            "end_time": float(clip.end_time),
            "length": float(clip.length),
            "color": int(getattr(clip, "color", 0)),
            "is_midi_clip": bool(getattr(clip, "is_midi_clip", False)),
            "is_audio_clip": bool(getattr(clip, "is_audio_clip", False)),
            "is_playing": bool(getattr(clip, "is_playing", False)),
        }
        info.update(self._serialize_clip_common(clip))
        if include_notes and info["is_midi_clip"]:
            info["notes"] = self._notes_from_clip(clip)
            info["note_count"] = len(info["notes"])
        return info

    def _serialize_sends(self, track):
        sends = []
        try:
            for i, send in enumerate(track.mixer_device.sends):
                sends.append({
                    "index": i,
                    "value": float(send.value),
                    "name": str(getattr(send, "name", "Send %d" % i)),
                })
        except Exception:
            pass
        return sends

    def _serialize_scenes(self):
        scenes = []
        try:
            for i, scene in enumerate(self._song.scenes):
                scenes.append({
                    "index": i,
                    "name": str(scene.name),
                    "tempo": self._safe_attr(scene, "tempo", float, None),
                    "is_triggered": bool(self._safe_attr(scene, "is_triggered", bool, False)),
                })
        except Exception as e:
            self.log_message("scenes serialize failed: " + str(e))
        return scenes

    def _serialize_cue_points(self):
        cues = []
        try:
            for cue in self._song.cue_points:
                cues.append({
                    "name": str(getattr(cue, "name", "")),
                    "time": float(getattr(cue, "time", 0.0)),
                })
        except Exception as e:
            self.log_message("cue_points serialize failed: " + str(e))
        return cues

    def _serialize_return_tracks(self, include_params=True):
        returns = []
        try:
            for i, track in enumerate(self._song.return_tracks):
                devices = []
                for d_i, device in enumerate(track.devices):
                    devices.append(
                        self._serialize_device(device, d_i, include_params=include_params)
                    )
                returns.append({
                    "index": i,
                    "name": track.name,
                    "mute": bool(track.mute),
                    "solo": bool(track.solo),
                    "volume": float(track.mixer_device.volume.value),
                    "panning": float(track.mixer_device.panning.value),
                    "devices": devices,
                })
                returns[-1].update(self._output_meters(track))
        except Exception as e:
            self.log_message("return_tracks serialize failed: " + str(e))
        return returns

    def _serialize_master_track(self, include_params=True):
        """Master chain: the bus compressor/limiter that shapes the final sound."""
        try:
            track = self._song.master_track
            devices = []
            for d_i, device in enumerate(track.devices):
                devices.append(
                    self._serialize_device(device, d_i, include_params=include_params)
                )
            result = {
                "volume": float(track.mixer_device.volume.value),
                "panning": float(track.mixer_device.panning.value),
                "devices": devices,
            }
            result.update(self._output_meters(track))
            return result
        except Exception as e:
            self.log_message("master_track serialize failed: " + str(e))
            return None

    def _get_clip_notes(self, track_index, clip_index):
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            track = self._song.tracks[track_index]
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            slot = track.clip_slots[clip_index]
            if not slot.has_clip:
                raise Exception("No clip in slot")
            clip = slot.clip
            if not getattr(clip, "is_midi_clip", False):
                raise Exception("Clip is not a MIDI clip")
            notes = self._notes_from_clip(clip)
            return {
                "track_index": track_index,
                "clip_index": clip_index,
                "clip_name": clip.name,
                "length": float(clip.length),
                "note_count": len(notes),
                "notes": notes,
            }
        except Exception as e:
            self.log_message("Error getting clip notes: " + str(e))
            raise

    def _get_device_parameters(self, track_index, device_index, track_type="track",
                               include_chains=True):
        try:
            track = self._resolve_track(track_index, track_type)
            if device_index < 0 or device_index >= len(track.devices):
                raise IndexError("Device index %s out of range ('%s' has %d devices)"
                                 % (device_index, track.name, len(track.devices)))
            device = track.devices[device_index]
            return {
                "track_index": track_index,
                "track_type": (track_type or "track").lower(),
                "track_name": track.name,
                "device": self._serialize_device(device, device_index, include_params=True,
                                                 include_chains=include_chains),
            }
        except Exception as e:
            self.log_message("Error getting device parameters: " + str(e))
            raise

    def _get_session_snapshot(self, include_notes=True, include_params=True):
        """Full v2 project state dump for trajectory dataset recording."""
        try:
            session = self._get_session_info()
            tracks = []
            for track_index, track in enumerate(self._song.tracks):
                clip_slots = []
                for slot_index, slot in enumerate(track.clip_slots):
                    clip_info = None
                    if slot.has_clip:
                        clip_info = self._serialize_session_clip(
                            slot.clip, include_notes=include_notes
                        )
                    clip_slots.append({
                        "index": slot_index,
                        "has_clip": bool(slot.has_clip),
                        "clip": clip_info,
                    })

                devices = []
                for device_index, device in enumerate(track.devices):
                    devices.append(
                        self._serialize_device(
                            device, device_index, include_params=include_params
                        )
                    )

                arrangement_clips = []
                try:
                    for clip in track.arrangement_clips:
                        arrangement_clips.append(
                            self._serialize_arrangement_clip(
                                clip, include_notes=include_notes
                            )
                        )
                except Exception as e:
                    self.log_message(
                        "arrangement_clips unavailable on track %d: %s"
                        % (track_index, str(e))
                    )

                tracks.append({
                    "index": track_index,
                    "name": track.name,
                    "is_audio_track": bool(track.has_audio_input),
                    "is_midi_track": bool(track.has_midi_input),
                    "mute": bool(track.mute),
                    "solo": bool(track.solo),
                    "arm": self._safe_arm(track),
                    "volume": float(track.mixer_device.volume.value),
                    "panning": float(track.mixer_device.panning.value),
                    "sends": self._serialize_sends(track),
                    "clip_slots": clip_slots,
                    "devices": devices,
                    "arrangement_clips": arrangement_clips,
                })
                tracks[-1].update(self._output_meters(track))

            return {
                "schema": "ableton_mcp_snapshot_v2",
                "session": session,
                "tracks": tracks,
                "scenes": self._serialize_scenes(),
                "return_tracks": self._serialize_return_tracks(
                    include_params=include_params
                ),
                "master_track": self._serialize_master_track(
                    include_params=include_params
                ),
                "cue_points": self._serialize_cue_points(),
                "include_notes": bool(include_notes),
                "include_params": bool(include_params),
            }
        except Exception as e:
            self.log_message("Error getting session snapshot: " + str(e))
            raise

    def _set_device_parameter(self, track_index, device_index, parameter_index, value,
                              track_type="track", parameter_name=None):
        try:
            track = self._resolve_track(track_index, track_type)
            if device_index < 0 or device_index >= len(track.devices):
                raise IndexError("Device index %s out of range ('%s' has %d devices)"
                                 % (device_index, track.name, len(track.devices)))
            device = track.devices[device_index]
            parameter_index, param = self._pick_parameter(device, parameter_index, parameter_name)
            value = float(value)
            if value < param.min or value > param.max:
                raise ValueError("%s takes %s..%s, got %s" % (param.name.strip(), param.min, param.max, value))
            old = float(param.value)
            param.value = value
            return {
                "track_index": track_index,
                "track_type": (track_type or "track").lower(),
                "device_index": device_index,
                "parameter_index": parameter_index,
                "name": param.name.strip(),
                "old_value": old,
                "value": float(param.value),
                "display": param.str_for_value(param.value),
                "min": float(param.min),
                "max": float(param.max),
            }
        except Exception as e:
            self.log_message("Error setting device parameter: " + str(e))
            raise

    def get_browser_tree(self, category_type="all"):
        """
        Get a simplified tree of browser categories.
        
        Args:
            category_type: Type of categories to get ('all', 'instruments', 'sounds', etc.)
            
        Returns:
            Dictionary with the browser tree structure
        """
        try:
            # Access the application's browser instance instead of creating a new one
            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
                
            # Check if browser is available
            if not hasattr(app, 'browser') or app.browser is None:
                raise RuntimeError("Browser is not available in the Live application")
            
            # Log available browser attributes to help diagnose issues
            browser_attrs = [attr for attr in dir(app.browser) if not attr.startswith('_')]
            self.log_message("Available browser attributes: {0}".format(browser_attrs))
            
            result = {
                "type": category_type,
                "categories": [],
                "available_categories": browser_attrs
            }
            
            # The full browser is far too large to serialise, so descend one
            # level and mark anything deeper with has_more. The MCP server
            # renders that as "[...]" and get_browser_items_at_path walks on
            # from there.
            max_depth = 1
            max_children = 64
            folder_count = [0]

            def process_item(item, depth=0):
                if not item:
                    return None

                children = getattr(item, 'children', None) or []
                is_folder = bool(children)
                if is_folder:
                    folder_count[0] += 1

                node = {
                    "name": item.name if hasattr(item, 'name') else "Unknown",
                    "is_folder": is_folder,
                    "is_device": hasattr(item, 'is_device') and item.is_device,
                    "is_loadable": hasattr(item, 'is_loadable') and item.is_loadable,
                    "uri": item.uri if hasattr(item, 'uri') else None,
                    "children": []
                }

                if is_folder and depth >= max_depth:
                    node["has_more"] = True
                    return node

                for child in children[:max_children]:
                    try:
                        processed = process_item(child, depth + 1)
                    except Exception as e:
                        self.log_message("Error processing browser child: {0}".format(str(e)))
                        continue
                    if processed:
                        node["children"].append(processed)
                if len(children) > max_children:
                    node["has_more"] = True

                return node

            # Process based on category type and available attributes
            if (category_type == "all" or category_type == "instruments") and hasattr(app.browser, 'instruments'):
                try:
                    instruments = process_item(app.browser.instruments)
                    if instruments:
                        instruments["name"] = "Instruments"  # Ensure consistent naming
                        result["categories"].append(instruments)
                except Exception as e:
                    self.log_message("Error processing instruments: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "sounds") and hasattr(app.browser, 'sounds'):
                try:
                    sounds = process_item(app.browser.sounds)
                    if sounds:
                        sounds["name"] = "Sounds"  # Ensure consistent naming
                        result["categories"].append(sounds)
                except Exception as e:
                    self.log_message("Error processing sounds: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "drums") and hasattr(app.browser, 'drums'):
                try:
                    drums = process_item(app.browser.drums)
                    if drums:
                        drums["name"] = "Drums"  # Ensure consistent naming
                        result["categories"].append(drums)
                except Exception as e:
                    self.log_message("Error processing drums: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "audio_effects") and hasattr(app.browser, 'audio_effects'):
                try:
                    audio_effects = process_item(app.browser.audio_effects)
                    if audio_effects:
                        audio_effects["name"] = "Audio Effects"  # Ensure consistent naming
                        result["categories"].append(audio_effects)
                except Exception as e:
                    self.log_message("Error processing audio_effects: {0}".format(str(e)))
            
            if (category_type == "all" or category_type == "midi_effects") and hasattr(app.browser, 'midi_effects'):
                try:
                    midi_effects = process_item(app.browser.midi_effects)
                    if midi_effects:
                        midi_effects["name"] = "MIDI Effects"
                        result["categories"].append(midi_effects)
                except Exception as e:
                    self.log_message("Error processing midi_effects: {0}".format(str(e)))
            
            # Try to process other potentially available categories
            for attr in browser_attrs:
                if attr not in ['instruments', 'sounds', 'drums', 'audio_effects', 'midi_effects'] and \
                   (category_type == "all" or category_type == attr):
                    try:
                        item = getattr(app.browser, attr)
                        if hasattr(item, 'children') or hasattr(item, 'name'):
                            category = process_item(item)
                            if category:
                                category["name"] = attr.capitalize()
                                result["categories"].append(category)
                    except Exception as e:
                        self.log_message("Error processing {0}: {1}".format(attr, str(e)))
            
            # The MCP server reports this back to the caller; without it the
            # header always claimed zero folders.
            result["total_folders"] = folder_count[0]

            self.log_message("Browser tree generated for {0} with {1} root categories".format(
                category_type, len(result['categories'])))
            return result
            
        except Exception as e:
            self.log_message("Error getting browser tree: {0}".format(str(e)))
            self.log_message(traceback.format_exc())
            raise
    
    _SEARCH_ITEM_BUDGET = 5000

    def _browser_root(self, path):
        """The browser item at "category/folder/...", or None."""
        browser = self.application().browser
        parts = [p for p in path.split("/") if p]
        if not parts:
            return None
        attr = parts[0].lower()
        item = getattr(browser, attr, None) if hasattr(browser, attr) else None
        for part in parts[1:]:
            if item is None:
                return None
            item = next((c for c in item.children if str(c.name).lower() == part.lower()), None)
        return item

    def _search_browser(self, query, roots=None, limit=25, loadable_only=True):
        """Breadth-first name search below the given browser paths. Every
        word of the query must appear in the name (case-insensitive)."""
        words = [w for w in str(query).lower().split() if w]
        if not words:
            raise ValueError("query is empty")
        limit = max(1, min(int(limit), 200))
        roots = roots or ["instruments", "sounds", "drums", "audio_effects", "midi_effects", "user_library"]
        results, examined, missing = [], 0, []
        queue = []
        for path in roots:
            item = self._browser_root(path)
            if item is None:
                missing.append(path)
            else:
                queue.append((path, item))
        while queue and len(results) < limit and examined < self._SEARCH_ITEM_BUDGET:
            path, item = queue.pop(0)
            for child in item.children:
                examined += 1
                name = str(child.name)
                child_path = path + "/" + name
                loadable = bool(getattr(child, "is_loadable", False))
                if all(w in name.lower() for w in words) and (loadable or not loadable_only):
                    results.append({"name": name, "path": child_path,
                                    "uri": getattr(child, "uri", None),
                                    "is_loadable": loadable,
                                    "is_folder": bool(getattr(child, "is_folder", False))})
                    if len(results) >= limit:
                        break
                if getattr(child, "is_folder", False):
                    queue.append((child_path, child))
        out = {"query": query, "results": results, "count": len(results), "items_examined": examined}
        if examined >= self._SEARCH_ITEM_BUDGET and len(results) < limit:
            out["note"] = ("stopped after %d items; search a narrower category or path for more"
                           % self._SEARCH_ITEM_BUDGET)
        if missing:
            out["unknown_roots"] = missing
        return out

    def get_browser_items_at_path(self, path):
        """
        Get browser items at a specific path.
        
        Args:
            path: Path in the format "category/folder/subfolder"
                 where category is one of: instruments, sounds, drums, audio_effects, midi_effects
                 or any other available browser category
                 
        Returns:
            Dictionary with items at the specified path
        """
        try:
            # Access the application's browser instance instead of creating a new one
            app = self.application()
            if not app:
                raise RuntimeError("Could not access Live application")
                
            # Check if browser is available
            if not hasattr(app, 'browser') or app.browser is None:
                raise RuntimeError("Browser is not available in the Live application")
            
            # Log available browser attributes to help diagnose issues
            browser_attrs = [attr for attr in dir(app.browser) if not attr.startswith('_')]
            self.log_message("Available browser attributes: {0}".format(browser_attrs))
                
            # Parse the path
            path_parts = path.split("/")
            if not path_parts:
                raise ValueError("Invalid path")
            
            # Determine the root category
            root_category = path_parts[0].lower()
            current_item = None
            
            # Check standard categories first
            if root_category == "instruments" and hasattr(app.browser, 'instruments'):
                current_item = app.browser.instruments
            elif root_category == "sounds" and hasattr(app.browser, 'sounds'):
                current_item = app.browser.sounds
            elif root_category == "drums" and hasattr(app.browser, 'drums'):
                current_item = app.browser.drums
            elif root_category == "audio_effects" and hasattr(app.browser, 'audio_effects'):
                current_item = app.browser.audio_effects
            elif root_category == "midi_effects" and hasattr(app.browser, 'midi_effects'):
                current_item = app.browser.midi_effects
            else:
                # Try to find the category in other browser attributes
                found = False
                for attr in browser_attrs:
                    if attr.lower() == root_category:
                        try:
                            current_item = getattr(app.browser, attr)
                            found = True
                            break
                        except Exception as e:
                            self.log_message("Error accessing browser attribute {0}: {1}".format(attr, str(e)))
                
                if not found:
                    # If we still haven't found the category, return available categories
                    return {
                        "path": path,
                        "error": "Unknown or unavailable category: {0}".format(root_category),
                        "available_categories": browser_attrs,
                        "items": []
                    }
            
            # Navigate through the path
            for i in range(1, len(path_parts)):
                part = path_parts[i]
                if not part:  # Skip empty parts
                    continue
                
                if not hasattr(current_item, 'children'):
                    return {
                        "path": path,
                        "error": "Item at '{0}' has no children".format('/'.join(path_parts[:i])),
                        "items": []
                    }
                
                found = False
                for child in current_item.children:
                    if hasattr(child, 'name') and child.name.lower() == part.lower():
                        current_item = child
                        found = True
                        break
                
                if not found:
                    return {
                        "path": path,
                        "error": "Path part '{0}' not found".format(part),
                        "items": []
                    }
            
            # Get items at the current path
            items = []
            if hasattr(current_item, 'children'):
                for child in current_item.children:
                    item_info = {
                        "name": child.name if hasattr(child, 'name') else "Unknown",
                        "is_folder": hasattr(child, 'children') and bool(child.children),
                        "is_device": hasattr(child, 'is_device') and child.is_device,
                        "is_loadable": hasattr(child, 'is_loadable') and child.is_loadable,
                        "uri": child.uri if hasattr(child, 'uri') else None
                    }
                    items.append(item_info)
            
            result = {
                "path": path,
                "name": current_item.name if hasattr(current_item, 'name') else "Unknown",
                "uri": current_item.uri if hasattr(current_item, 'uri') else None,
                "is_folder": hasattr(current_item, 'children') and bool(current_item.children),
                "is_device": hasattr(current_item, 'is_device') and current_item.is_device,
                "is_loadable": hasattr(current_item, 'is_loadable') and current_item.is_loadable,
                "items": items
            }
            
            self.log_message("Retrieved {0} items at path: {1}".format(len(items), path))
            return result
            
        except Exception as e:
            self.log_message("Error getting browser items at path: {0}".format(str(e)))
            self.log_message(traceback.format_exc())
            raise
