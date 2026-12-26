#!/usr/bin/env python3
"""
Simple Torrent Adder GUI using native macOS dialogs via osascript
Fetches directories from the torrent-api service
Auto-suggests download directory based on torrent name
"""

import json
import base64
import urllib.request
import urllib.error
import urllib.parse
import subprocess
import sys
import re
from pathlib import Path


def http_request(url, data=None, headers=None, proxy=None, timeout=30):
    """Make HTTP request, optionally through SOCKS5 proxy using curl"""
    headers = headers or {}
    
    if proxy and proxy.get("enabled"):
        # Use curl for SOCKS5 proxy support
        proxy_url = f"socks5://{proxy['host']}:{proxy['port']}"
        
        cmd = ["curl", "-s", "-i", "--max-time", str(timeout), "--proxy", proxy_url]
        
        for key, value in headers.items():
            cmd.extend(["-H", f"{key}: {value}"])
        
        if data:
            cmd.extend(["-X", "POST", "-d", data.decode() if isinstance(data, bytes) else data])
        
        cmd.append(url)
        
        result = subprocess.run(cmd, capture_output=True, text=True)
        
        if result.returncode != 0:
            raise Exception(f"Curl error: {result.stderr}")
        
        # Parse response - split headers and body
        parts = result.stdout.split("\r\n\r\n", 1)
        header_lines = parts[0].split("\r\n")
        body = parts[1] if len(parts) > 1 else ""
        
        # Parse status code
        status_line = header_lines[0]
        status_code = int(status_line.split()[1])
        
        # Parse headers
        resp_headers = {}
        for line in header_lines[1:]:
            if ": " in line:
                k, v = line.split(": ", 1)
                resp_headers[k.lower()] = v
        
        if status_code == 409:
            raise HTTPError409(resp_headers.get("x-transmission-session-id", ""))
        elif status_code >= 400:
            raise Exception(f"HTTP {status_code}")
        
        return body, resp_headers
    else:
        # Use urllib for direct connections
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode(), dict(resp.headers)
        except urllib.error.HTTPError as e:
            if e.code == 409:
                raise HTTPError409(e.headers.get("X-Transmission-Session-Id", ""))
            raise


class HTTPError409(Exception):
    """Custom exception for 409 responses with session ID"""
    def __init__(self, session_id):
        self.session_id = session_id
        super().__init__("409 Conflict")


class TransmissionClient:
    def __init__(self, host=None, port=None, username=None, password=None, proxy=None, url=None, timeout=30):
        self.url = url or f"http://{host}:{port}/transmission/rpc"
        self.session_id = None
        self.auth_header = None
        self.proxy = proxy
        self.timeout = timeout
        if username and password:
            credentials = base64.b64encode(f"{username}:{password}".encode()).decode()
            self.auth_header = f"Basic {credentials}"
    
    def _request(self, method, arguments=None):
        payload = json.dumps({"method": method, "arguments": arguments or {}})
        headers = {"Content-Type": "application/json"}
        if self.auth_header:
            headers["Authorization"] = self.auth_header
        if self.session_id:
            headers["X-Transmission-Session-Id"] = self.session_id
        
        try:
            response, resp_headers = http_request(
                self.url, 
                data=payload.encode(), 
                headers=headers, 
                proxy=self.proxy,
                timeout=self.timeout
            )
            return json.loads(response)
        except HTTPError409 as e:
            self.session_id = e.session_id
            return self._request(method, arguments)
        except Exception as e:
            raise Exception(f"Request failed: {e}")
    
    def add_torrent(self, torrent_source, download_dir):
        """Add torrent from local file or magnet link"""
        args = {"paused": False}
        
        if torrent_source.startswith("magnet:"):
            args["filename"] = torrent_source
        else:
            with open(torrent_source, "rb") as f:
                args["metainfo"] = base64.b64encode(f.read()).decode()
        
        if download_dir:
            args["download-dir"] = download_dir
        result = self._request("torrent-add", args)
        return result.get("arguments", {})


class APITorrentClient:
    """Client that adds torrents via the server API (for remote mode)"""
    def __init__(self, api_base_url, headers=None):
        self.api_base_url = api_base_url
        self.headers = headers or {}

    def add_torrent(self, torrent_source, download_dir):
        body = {"download_dir": download_dir}
        if torrent_source.startswith("magnet:"):
            body["magnet"] = torrent_source
        else:
            with open(torrent_source, "rb") as f:
                body["metainfo"] = base64.b64encode(f.read()).decode()

        headers = {**self.headers, "Content-Type": "application/json"}
        resp, _ = http_request(
            f"{self.api_base_url}/torrent/add",
            data=json.dumps(body).encode(),
            headers=headers,
            timeout=30
        )
        return json.loads(resp)


def osascript(script):
    result = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return result.stdout.strip(), result.returncode


def show_progress(message):
    """Show a non-blocking progress dialog, returns process handle to dismiss later"""
    script = f'display dialog "{message}" with title "Torrent Adder" buttons {{"Cancel"}} giving up after 120 with icon note'
    return subprocess.Popen(["osascript", "-e", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def dismiss_progress(proc):
    """Dismiss progress dialog. Returns False if user clicked Cancel."""
    if proc.poll() is None:
        proc.terminate()
        proc.wait()
        return True
    # Process already exited — user clicked Cancel
    return proc.returncode == 0


def show_error(message):
    osascript(f'display dialog "{message}" with title "Torrent Adder" buttons {{"OK"}} default button "OK" with icon stop')


def show_info(message):
    osascript(f'display dialog "{message}" with title "Torrent Adder" buttons {{"OK"}} default button "OK" with icon note')


def choose_from_list(items, prompt, default_item=None):
    items_str = ", ".join(f'"{item}"' for item in items)
    default = default_item if default_item and default_item in items else items[0]
    script = f'choose from list {{{items_str}}} with prompt "{prompt}" with title "Torrent Adder" default items {{"{default}"}}'
    result, code = osascript(script)
    if code != 0 or result == "false":
        return None
    return result


def ask_yes_no(prompt, title="Torrent Adder"):
    """Show yes/no dialog, returns True for yes, False for no"""
    script = f'display dialog "{prompt}" with title "{title}" buttons {{"Choose Other", "Yes"}} default button "Yes"'
    result, code = osascript(script)
    if code != 0:
        return None  # Cancelled
    return "Yes" in result


def ask_yes_no_proxy(prompt, proxy_default=False, title="Torrent Adder"):
    """Show yes/no dialog with proxy checkbox, returns (choice, use_proxy)"""
    checked = "true" if proxy_default else "false"
    script = f'''
    tell application "System Events"
        activate
        set dialogResult to display dialog "{prompt}" with title "{title}" buttons {{"Choose Other", "Yes"}} default button "Yes"
    end tell
    return button returned of dialogResult
    '''
    # AppleScript dialogs don't support checkboxes easily, use a different approach
    # Show a second quick dialog if proxy is configured
    result, code = osascript(f'display dialog "{prompt}" with title "{title}" buttons {{"Choose Other", "Yes"}} default button "Yes"')
    if code != 0:
        return None, proxy_default
    return "Yes" in result, proxy_default


def ask_with_proxy_option(prompt, proxy_enabled=False, title="Torrent Adder"):
    """Show dialog with proxy toggle option - returns (confirmed, use_proxy)"""
    if proxy_enabled:
        buttons = '{"Cancel", "No Proxy", "Use Proxy"}'
        default = '"Use Proxy"'
    else:
        buttons = '{"Cancel", "Use Proxy", "Direct"}'
        default = '"Direct"'
    
    script = f'display dialog "{prompt}" with title "{title}" buttons {buttons} default button {default}'
    result, code = osascript(script)
    if code != 0:
        return None, False
    
    use_proxy = "Proxy" in result and "No Proxy" not in result
    cancelled = "Cancel" in result
    if cancelled:
        return None, False
    return True, use_proxy


def show_settings_dialog(config):
    """Show settings dialog when app is launched directly (no torrent file)"""
    proxy = config.get("proxy", {})
    proxy_configured = proxy.get("host") and proxy.get("port")
    proxy_enabled = proxy.get("enabled", False)
    
    # Build status message
    status_lines = [
        f"Transmission: {config.get('host', 'not set')}:{config.get('port', 9091)}",
        f"Directory API: {config.get('api_host', 'not set')}:{config.get('api_port', 8765)}",
    ]
    
    remote = config.get("remote", {})
    if remote.get("api_url"):
        status_lines.append(f"Remote API: {remote['api_url']}")
    
    if proxy_configured:
        proxy_status = "ON" if proxy_enabled else "OFF"
        status_lines.append(f"Proxy: {proxy.get('host')}:{proxy.get('port')} ({proxy_status})")
    else:
        status_lines.append("Proxy: not configured")
    
    status = "\\n".join(status_lines)
    
    # Show dialog with options
    if proxy_configured:
        if proxy_enabled:
            buttons = '{"Close", "Test Connection", "Disable Proxy"}'
        else:
            buttons = '{"Close", "Test Connection", "Enable Proxy"}'
    else:
        buttons = '{"Close", "Test Connection"}'
    
    script = f'display dialog "TorrentAdder Settings\\n\\n{status}" with title "Torrent Adder" buttons {buttons} default button "Close"'
    result, code = osascript(script)
    
    if code != 0 or "Close" in result:
        return
    
    if "Enable Proxy" in result:
        # Update config to enable proxy
        update_proxy_setting(config, True)
        show_info("Proxy enabled.\\nRestart the app to apply.")
    elif "Disable Proxy" in result:
        # Update config to disable proxy
        update_proxy_setting(config, False)
        show_info("Proxy disabled.\\nRestart the app to apply.")
    elif "Test" in result:
        # Test connection
        test_connection(config)


def update_proxy_setting(config, enabled):
    """Update proxy enabled setting in config file"""
    config_path = Path.home() / ".config" / "torrent-adder" / "config.json"
    if config_path.exists():
        with open(config_path) as f:
            cfg = json.load(f)
        
        if "proxy" not in cfg:
            cfg["proxy"] = {"host": "127.0.0.1", "port": 1080}
        cfg["proxy"]["enabled"] = enabled
        
        with open(config_path, 'w') as f:
            json.dump(cfg, f, indent=4)


def test_connection(config):
    """Test connection to Transmission and API (local + remote)"""
    proxy = config.get("proxy") if config.get("proxy", {}).get("enabled") else None
    results = []
    
    # Test local API
    try:
        api_host = config.get("api_host", config["host"])
        api_port = config.get("api_port", 8765)
        body, _ = http_request(f"http://{api_host}:{api_port}/", proxy=proxy, timeout=LOCAL_TIMEOUT)
        results.append("✓ Local API: OK")
    except Exception as e:
        results.append(f"✗ Local API: {e}")
    
    # Test local Transmission
    try:
        client = TransmissionClient(
            config["host"], config["port"],
            config.get("username"), config.get("password"),
            proxy=proxy
        )
        client._request("session-get")
        results.append("✓ Local Transmission: OK")
    except Exception as e:
        results.append(f"✗ Local Transmission: {e}")
    
    # Test remote if configured
    remote = config.get("remote", {})
    r_user = remote.get("username") or config.get("username")
    r_pass = remote.get("password") or config.get("password")
    remote_headers = {}
    if r_user and r_pass:
        cred = base64.b64encode(f"{r_user}:{r_pass}".encode()).decode()
        remote_headers["Authorization"] = f"Basic {cred}"

    if remote.get("api_url"):
        try:
            body, _ = http_request(f"{remote['api_url']}/", headers=remote_headers, timeout=5)
            results.append("✓ Remote API: OK")
        except Exception as e:
            results.append(f"✗ Remote API: {e}")

        # Test remote Transmission (via API proxy)
        try:
            body, _ = http_request(f"{remote['api_url']}/torrents", headers=remote_headers, timeout=5)
            data = json.loads(body)
            count = len(data.get("torrents", []))
            results.append(f"✓ Remote Transmission (via API): OK ({count} torrents)")
        except Exception as e:
            results.append(f"✗ Remote Transmission (via API): {e}")
    
    proxy_status = "via proxy" if proxy else "direct"
    show_info(f"Connection Test ({proxy_status})\\n\\n" + "\\n".join(results))


def ask_text_input(prompt, default="", title="Torrent Adder"):
    """Show text input dialog, returns entered text or None if cancelled"""
    script = f'display dialog "{prompt}" with title "{title}" default answer "{default}" buttons {{"Cancel", "OK"}} default button "OK"'
    result, code = osascript(script)
    if code != 0:
        return None
    # Extract text from result like "button returned:OK, text returned:Some Text"
    match = re.search(r'text returned:(.*)$', result)
    if match:
        return match.group(1).strip()
    return None


def load_config():
    config_paths = [
        Path.home() / ".config" / "torrent-adder" / "config.json",
        Path(__file__).parent / "config.json",
    ]
    for path in config_paths:
        if path.exists():
            with open(path) as f:
                return json.load(f)
    return {
        "host": "192.168.1.100", "port": 9091,
        "username": "", "password": "",
        "api_host": "192.168.1.100", "api_port": 8765
    }


LOCAL_TIMEOUT = 2  # seconds - very short for local network check


def resolve_connection(config):
    """Try local first (2s timeout), fall back to remote URLs.
    Returns (api_base_url, transmission_client, mode_label, api_headers)"""
    proxy = config.get("proxy") if config.get("proxy", {}).get("enabled") else None
    api_host = config.get("api_host", config["host"])
    api_port = config.get("api_port", 8765)
    local_api_url = f"http://{api_host}:{api_port}"

    # Try local
    try:
        http_request(f"{local_api_url}/", proxy=proxy, timeout=LOCAL_TIMEOUT)
        # API reachable, return a client with normal timeout for actual use
        client = TransmissionClient(
            config["host"], config["port"],
            config.get("username"), config.get("password"),
            proxy=proxy, timeout=30
        )
        return local_api_url, client, "local", {}
    except Exception:
        pass

    # Try remote — use API for everything (directories + torrent add)
    remote = config.get("remote", {})
    remote_api = remote.get("api_url")
    if not remote_api:
        raise Exception("Local unreachable and no remote configured")

    # Build basic auth header for remote API
    r_user = remote.get("username") or config.get("username")
    r_pass = remote.get("password") or config.get("password")
    api_headers = {}
    if r_user and r_pass:
        cred = base64.b64encode(f"{r_user}:{r_pass}".encode()).decode()
        api_headers["Authorization"] = f"Basic {cred}"

    try:
        http_request(f"{remote_api}/", headers=api_headers, timeout=10)
        client = APITorrentClient(remote_api, api_headers)
        return remote_api, client, "remote", api_headers
    except Exception as e:
        raise Exception(f"Both local and remote unreachable: {e}")


def fetch_directories(api_base_url, proxy=None, headers=None):
    """Fetch directory options from the API, returns (dirs_list, tv_shows_list, tv_base_path)"""
    dirs = []
    tv_shows = []
    tv_base = "/media/lacie/Media/TV Shows"
    
    try:
        # Movies
        body, _ = http_request(f"{api_base_url}/movies", proxy=proxy, headers=headers, timeout=5)
        data = json.loads(body)
        dirs.append(("Movies", data["path"]))
        
        # Downloads
        body, _ = http_request(f"{api_base_url}/downloads", proxy=proxy, headers=headers, timeout=5)
        data = json.loads(body)
        dirs.append(("Downloads", data["path"]))
        
        # Add special options
        dirs.append(("── New TV Show Folder ──", "__NEW_TV__"))
        
        # TV shows
        body, _ = http_request(f"{api_base_url}/tvshows", proxy=proxy, headers=headers, timeout=5)
        data = json.loads(body)
        tv_base = data["base"]
        for show in data["shows"]:
            dirs.append((f"TV: {show}", f"{tv_base}/{show}"))
            tv_shows.append(show.lower())
    except:
        dirs = [
            ("Movies", "/media/lacie/Media/Movies"),
            ("Downloads", "/media/lacie/Downloads"),
            ("── New TV Show Folder ──", "__NEW_TV__"),
        ]
    
    return dirs, tv_shows, tv_base


def bdecode_string(data, idx):
    """Decode a bencoded string, return (string, next_index)"""
    colon = data.index(b':', idx)
    length = int(data[idx:colon])
    start = colon + 1
    return data[start:start + length], start + length

def bdecode(data, idx=0):
    """Simple bencoded data decoder"""
    if data[idx:idx+1] == b'd':  # dict
        idx += 1
        result = {}
        while data[idx:idx+1] != b'e':
            key, idx = bdecode_string(data, idx)
            result[key], idx = bdecode(data, idx)
        return result, idx + 1
    elif data[idx:idx+1] == b'l':  # list
        idx += 1
        result = []
        while data[idx:idx+1] != b'e':
            item, idx = bdecode(data, idx)
            result.append(item)
        return result, idx + 1
    elif data[idx:idx+1] == b'i':  # int
        end = data.index(b'e', idx)
        return int(data[idx+1:end]), end + 1
    elif data[idx:idx+1].isdigit():  # string
        return bdecode_string(data, idx)
    else:
        raise ValueError(f"Unknown type at {idx}")

def get_torrent_name(torrent_path):
    """Extract name from .torrent file metadata"""
    try:
        with open(torrent_path, 'rb') as f:
            data = f.read()
        decoded, _ = bdecode(data)
        if b'info' in decoded and b'name' in decoded[b'info']:
            return decoded[b'info'][b'name'].decode('utf-8', errors='replace')
    except:
        pass
    # Fallback to filename
    return Path(torrent_path).stem


def extract_torrent_name(torrent_source):
    """Extract display name from magnet link or .torrent file"""
    if torrent_source.startswith("magnet:"):
        dn_match = re.search(r'dn=([^&]+)', torrent_source)
        if dn_match:
            return urllib.parse.unquote_plus(dn_match.group(1))
        return "Magnet link"
    else:
        # Parse .torrent file for actual name
        return get_torrent_name(torrent_source)


def detect_tv_show(name, tv_shows):
    """Try to match torrent name to existing TV show directory"""
    
    # Common TV patterns: Show.Name.S01E01, Show Name S01E01, season packs
    # (Show.Name.S01.1080p, Show Name Season 1). Extract everything before them.
    tv_pattern = re.match(
        r'^(.+?)[.\s_-]+(?:[Ss]\d{1,2}(?=[Ee]\d|[^A-Za-z0-9]|$)|[Ss]eason[.\s_-]*\d{1,2})',
        name)
    if not tv_pattern:
        return None

    def normalize(s):
        # "Spartacus.House.of.Ashur" -> "spartacus house of ashur";
        # drop a trailing year: "The.Institute.2025" / "Doctor Who (2005)"
        s = re.sub(r'[._\-()\[\]]', ' ', s).lower()
        s = re.sub(r'\s+', ' ', s).strip()
        return re.sub(r'\s(19|20)\d{2}$', '', s)

    potential_show = normalize(tv_pattern.group(1))

    best_match = None
    best_score = 0

    for show in tv_shows:
        show_normalized = normalize(show)
        
        # Exact match
        if potential_show == show_normalized:
            return show
        
        # Check if one starts with the other (prefix matching)
        # "spartacus house of ashur" should match "Spartacus House of Ashur"
        # "spartacus" folder should also match "spartacus house of ashur" torrent
        if potential_show.startswith(show_normalized) or show_normalized.startswith(potential_show):
            # Score by length of match - prefer longer matches
            match_len = min(len(potential_show), len(show_normalized))
            if match_len > best_score:
                best_score = match_len
                best_match = show
    
    return best_match


def main():
    torrent_source = sys.argv[1] if len(sys.argv) > 1 else None
    
    config = load_config()
    
    # If no torrent provided, show settings dialog
    if not torrent_source:
        show_settings_dialog(config)
        sys.exit(0)
    
    is_magnet = torrent_source.startswith("magnet:")
    
    if not is_magnet:
        torrent_path = Path(torrent_source)
        if not torrent_path.exists():
            show_error(f"File not found:\\n{torrent_source}")
            sys.exit(1)
    
    api_host = config.get("api_host", config["host"])
    api_port = config.get("api_port", 8765)
    proxy = config.get("proxy") if config.get("proxy", {}).get("enabled") else None
    
    # Resolve connection: try local first (2s), then remote
    progress = show_progress("Connecting...")
    try:
        api_base_url, client, conn_mode, api_headers = resolve_connection(config)
    except Exception as e:
        dismiss_progress(progress)
        show_error(f"Cannot connect:\\n\\n{e}")
        sys.exit(1)

    # Fetch directories
    dir_options, tv_shows, tv_base = fetch_directories(
        api_base_url, proxy if conn_mode == "local" else None, api_headers
    )
    if not dismiss_progress(progress):
        sys.exit(0)  # User cancelled
    display_names = [d[0] for d in dir_options]
    
    # Get torrent name
    torrent_name = extract_torrent_name(torrent_source)
    
    # Try to auto-detect TV show
    suggested_dir = None
    matched_show = detect_tv_show(torrent_name, tv_shows)
    if matched_show:
        # Find the display name for this show
        for name, path in dir_options:
            if name.lower() == f"tv: {matched_show}".lower():
                suggested_dir = name
                break
    
    # Truncate name for display
    display_name = torrent_name
    if len(display_name) > 50:
        display_name = display_name[:47] + "..."
    
    # If we have a suggested directory, ask for confirmation first
    selected = None
    selected_path = None
    
    if suggested_dir:
        # Find the path for suggested dir
        for name, path in dir_options:
            if name == suggested_dir:
                suggested_path = path
                break
        
        # Ask user to confirm
        confirm = ask_yes_no(
            f"Add to {suggested_dir}?\\n\\n{display_name}"
        )
        
        if confirm is None:
            # User cancelled
            sys.exit(0)
        elif confirm:
            # User agreed
            selected = suggested_dir
            selected_path = suggested_path
        # else: User wants to choose other - fall through to list
    
    # Show full list if no suggestion or user wants to choose
    if not selected:
        selected = choose_from_list(
            display_names,
            f"Download directory for:\\n{display_name}"
        )
        
        if not selected:
            sys.exit(0)
        
        # Handle special options
        if selected == "── New TV Show Folder ──":
            # Extract suggested folder name from torrent
            suggested_name = ""
            tv_pattern = re.match(r'^(.+?)[.\s][Ss]\d{1,2}[Ee]\d{1,2}', torrent_name)
            if tv_pattern:
                suggested_name = tv_pattern.group(1).replace('.', ' ').strip()
            
            folder_name = ask_text_input(
                "Enter new TV show folder name:",
                default=suggested_name
            )
            if not folder_name:
                sys.exit(0)
            selected_path = f"{tv_base}/{folder_name}"
        else:
            # Find the actual path
            for name, path in dir_options:
                if name == selected:
                    selected_path = path
                    break
    
    if not selected_path:
        show_error("Could not find selected directory")
        sys.exit(1)
    
    # Add torrent
    progress = show_progress("Adding torrent...")
    try:
        result = client.add_torrent(torrent_source, selected_path)
        dismiss_progress(progress)

        if "torrent-added" in result:
            name = result["torrent-added"].get("name", torrent_name)
            mode_tag = " (remote)" if conn_mode == "remote" else ""
            show_info(f"✓ Torrent added!{mode_tag}\\n\\n{name}\\n\\nDownloading to:\\n{selected_path}")
        elif "torrent-duplicate" in result:
            name = result["torrent-duplicate"].get("name", torrent_name)
            show_error(f"Torrent already exists:\\n\\n{name}")
        elif not result:
            show_error("No response from Transmission")
        else:
            show_info(f"Torrent added to:\\n{selected_path}")
            
    except Exception as e:
        dismiss_progress(progress)
        show_error(f"Failed to add torrent:\\n\\n{e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
