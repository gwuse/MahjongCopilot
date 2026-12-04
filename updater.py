""" Updater class for getting update info from website and update the main program"""
import hashlib
import threading
import subprocess
import sys
import os
import pathlib
import re
import shutil
import zipfile
from enum import Enum,auto
from urllib.parse import urlparse
import requests

from common.utils import Folder, WEBSITE
import common.utils as utils
from common.log_helper import LOGGER

VERSION_FILE = "version"
UPDATE_FILE = "MahjongCopilot.zip"
HELP_PATH = r"/help"
UPSTREAM_UPDATE_HOSTS = ("update.mjcopilot.com",)

""" how to release update:
- Use Pyinstaller to pack to executables.
- select main executable and files needed (like resources folder), zip into archive
- Upload zip and version file to website update folder
"""

class UpdateStatus(Enum):
    """ Update status enum"""
    NONE = 0
    CHECKING = auto()
    NO_UPDATE = auto()
    NEW_VERSION = auto()
    DOWNLOADING = auto()
    UNZIPPING = auto()
    PREPARED = auto()           # update download/unzipped and ready to apply
    ERROR = auto()
    BLOCKED = auto()            # upstream overwrite protection active

    
class Updater:
    """ handles version check and update"""
    def __init__(self, update_url:str, allow_upstream_update:bool=False):
        self.urlbase:str = update_url or ""
        if self.urlbase and not self.urlbase.endswith("/"):
            self.urlbase += "/"
        self.allow_upstream_update:bool = bool(allow_upstream_update)
        self.timeout_dl:int = 15
        # read version number from file "version"
        try:
            self.local_version = None
            with open(utils.sub_file(".", VERSION_FILE), 'r', encoding='utf-8') as f:
                self.local_version = str(f.read()).strip()
        except:#pylint:disable=bare-except
            LOGGER.error("Cannot read version file!")
            
        self.web_version:str = '0'
        self.dl_progress:str = ""               # downloaded percentage
        self.update_status:UpdateStatus = UpdateStatus.NONE
        self.update_exception:Exception = None
        
        self.help_html:str = None       # help html text from web
        self.help_exception:Exception = None
        
    
    def load_help(self):
        """ update html in thread"""
        def task_update():
            url = WEBSITE + HELP_PATH
            LOGGER.info("Loading help html from %s", url)
            html_text = self.get_html(url)
            if html_text is None:
                self.help_html = f"""Error loading <a href="{url}">{url}help</a><br>{self.help_exception}"""
                LOGGER.warning(self.help_html)
            else:
                self.help_html = html_text
                LOGGER.info("Finished loading help html")
                
        threading.Thread(
            name="UpdateHTML",
            target=task_update,
            daemon=True
        ).start()
        
    
    def get_html(self, url:str) -> str:
        """ get html text from url, and process it"""
        try:
            self.help_exception = None        
            response = requests.get(url, timeout=15) # Send a GET request to the URL
            # Check if the request was successful (HTTP status code 200)
            if response.status_code != 200:
                response.raise_for_status()
            
            # process text: remove/replace some tags
            res_text = response.text
            rm_patterns = [
                r'<script[^>]*>.*?</script>',
                r'<meta[^>]*>',
                r'<title[^>]*>.*?</title>',
                r'<link[^>]*>',
                r'<img[^>]*>',
                r'<nav[^>]*>',
            ]   # patterns to remove
            for p in rm_patterns:
                res_text = re.sub(p, '', res_text, flags=re.DOTALL)
            rep_patterns = {
                r'<code[^>]*>(.*?)</code>': lambda m: f'<i>{m.group(1)}</i>',
            }
            for p, r in rep_patterns.items():
                res_text = re.sub(p, r, res_text, flags=re.DOTALL)            
            return res_text
                
        except Exception as e:
            self.help_exception = e
            return None
    
    
    def is_upstream_blocked(self) -> bool:
        """Return True when overwrite protection blocks updates from upstream host."""
        if self.allow_upstream_update:
            return False
        if not self.urlbase:
            return True
        host = (urlparse(self.urlbase).hostname or "").lower()
        return any(host == h or host.endswith("." + h) for h in UPSTREAM_UPDATE_HOSTS)

    def check_update(self):
        """ check for update in thread. update web version number"""
        if self.is_upstream_blocked():
            self.update_status = UpdateStatus.BLOCKED
            LOGGER.info("Upstream auto-update blocked by overwrite protection (%s)", self.urlbase)
            return

        def check_ver():
            try:
                self.update_status = UpdateStatus.CHECKING
                res = requests.get(self.urlbase + VERSION_FILE, timeout=10)
                self.web_version = res.text.strip()
                LOGGER.debug("Check update: Local version=%s, Web version=%s", self.local_version, self.web_version)
                if self.is_webversion_newer():
                    self.update_status = UpdateStatus.NEW_VERSION
                else:
                    self.update_status = UpdateStatus.NO_UPDATE
            except Exception as e:
                self.update_exception = e
                self.update_status = UpdateStatus.ERROR
                LOGGER.error(e)
        
        t = threading.Thread(
            target=check_ver,
            name="Check_update",
            daemon=True
        )
        t.start()
        
    
    def is_webversion_newer(self) -> bool:
        """ check if web version is newer than local version"""        
        try:
            if self.web_version:
                local_parts = tuple(int(part) for part in self.local_version.strip().split("."))
                web_parts = tuple(int(part) for part in self.web_version.strip().split("."))
                return web_parts > local_parts
        except Exception:  # pylint: disable=broad-exception-caught
            return False
        return False
        
        
    def download_file(self, fname:str) -> str:
        """ download file and update progress (blocking)
        Params:
            fname (str): file name to download
        returns:
            str: downloaded file path"""        
        save_file = utils.sub_file(Folder.TEMP, fname)
        with requests.get(self.urlbase + fname, stream=True, timeout=self.timeout_dl) as res:
            res.raise_for_status()
            total_length = int(res.headers.get('content-length', 0))
            downloaded = 0

            # write in chunks and update progress
            with open(save_file, 'wb') as file:
                for chunk in res.iter_content(chunk_size=8192):
                    file.write(chunk)
                    # update progress
                    downloaded += len(chunk)
                    pct = downloaded/total_length*100 if total_length > 0 else 0
                    self.dl_progress = f"{downloaded/1000/1000:.1f}/{total_length/1000/1000:.1f} MB ({pct:.1f}%)"
        return save_file
    
                    
    @staticmethod
    def verify_sha256(file_path:str, expected_sha256:str) -> bool:
        """ Verify file SHA-256 hex digest against expected value."""
        sha256 = hashlib.sha256()
        with open(file_path, 'rb') as f:
            for chunk in iter(lambda: f.read(65536), b''):
                sha256.update(chunk)
        return sha256.hexdigest().lower() == expected_sha256.strip().lower()

    def _verify_download_if_checksum_available(self, fname:str, local_path:str):
        """ If server publishes <fname>.sha256, verify the downloaded archive matches it."""
        checksum_url = self.urlbase + fname + ".sha256"
        try:
            res = requests.get(checksum_url, timeout=10)
            if res.status_code == 404:
                return
            res.raise_for_status()
            expected = res.text.strip().split()[0]
            if not self.verify_sha256(local_path, expected):
                raise RuntimeError(f"Checksum mismatch for downloaded update {fname}")
            LOGGER.info("Update package SHA-256 verified.")
        except requests.RequestException as e:
            LOGGER.warning("Could not fetch checksum file %s: %s", checksum_url, e)

    def unzip_file(self, fname:str) -> str:
        """ unzip file to its folder safely (prevents Zip Slip path traversal).
        returns:
            str: extracted folder path
        """
        f_path = os.path.dirname(fname)
        extract_path = (utils.sub_folder(f_path) / Folder.UPDATE).resolve()
        if extract_path.exists():
            shutil.rmtree(extract_path)
        extract_path.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(fname, 'r') as zip_ref:
            for member in zip_ref.infolist():
                target_path = (extract_path / member.filename).resolve()
                if not target_path.is_relative_to(extract_path):
                    raise ValueError(f"Unsafe path in update archive: {member.filename}")
            zip_ref.extractall(extract_path)
        return str(extract_path)
    
                        
    def prepare_update(self):
        """ Prepare update in thread: download and unzip file"""
        if self.is_upstream_blocked():
            self.update_status = UpdateStatus.BLOCKED
            self.update_exception = RuntimeError("Upstream auto-update is blocked by overwrite protection.")
            return
        if self.web_version != '0' and not self.is_webversion_newer():
            self.update_status = UpdateStatus.ERROR
            self.update_exception = RuntimeError("Refusing to download non-newer version.")
            return
        if sys.platform == "win32":     # check system support
            pass
        else:
            self.update_status = UpdateStatus.ERROR
            self.update_exception = RuntimeError("Update only supports Windows for now.")
            return
        
        def update_task():
            try:
                self.update_status = UpdateStatus.DOWNLOADING
                LOGGER.debug("Downloading update: %s", UPDATE_FILE)
                fname = self.download_file(UPDATE_FILE)
                self._verify_download_if_checksum_available(UPDATE_FILE, fname)
                self.update_status = UpdateStatus.UNZIPPING
                self.unzip_file(fname)
                # self.start_update()
                self.update_status = UpdateStatus.PREPARED
                LOGGER.debug("Update prepared, status OK")
            except Exception as e:
                self.update_exception = e
                self.update_status = UpdateStatus.ERROR
                LOGGER.error(e)
            
        t = threading.Thread(
            target=update_task,
            name="UpdateThread",
            daemon=True
        )
        t.start()
        
        
    def start_update(self):
        """ Call batch command to start update and then restart main program """
        if self.is_upstream_blocked():
            raise RuntimeError("Upstream auto-update is blocked by overwrite protection.")
        if self.web_version != '0' and not self.is_webversion_newer():
            raise RuntimeError("Refusing to downgrade or overwrite with non-newer version.")
        if not getattr(sys, 'frozen', False):
            raise RuntimeError("Auto-update is only supported for packaged executables, not source runs.")
        
        if sys.platform == "win32":
            exec_path = sys.executable
            exec_name = os.path.basename(exec_path)
            root_folder = str(utils.sub_folder("."))
            update_folder = str(utils.sub_folder(Folder.TEMP)/Folder.UPDATE)
            cmd = f"""
            @echo off
            echo Updating {exec_name} ...
            timeout /t 3 /nobreak
            echo Killing process {exec_name}...
            taskkill /IM {exec_name} /F
            timeout /t 3 /nobreak
            echo copying new file...
            set "sourceDir={update_folder}\\*"
            set "destDir={root_folder}"
            xcopy %sourceDir% %destDir% /s /e /y
            echo Update completed. Restarting {exec_name}...            
            start {exec_name}
            timeout /t 5 /nobreak
            """
            # save it to a batchfile
            batch_file = utils.sub_file(Folder.TEMP, "update.bat")
            with open(batch_file, "w", encoding="utf-8") as f:
                f.write(cmd)
            subprocess.Popen(
                ['cmd.exe', '/c', batch_file],
                creationflags=subprocess.CREATE_NEW_CONSOLE)
            sys.exit(0)

        elif sys.platform == "darwin":
            exec_name = os.path.basename(sys.executable)
            root_folder = str(utils.sub_folder("."))
            update_folder = str(utils.sub_folder(Folder.TEMP)/Folder.UPDATE)
            cmd = f"""
            #!/bin/bash
            echo "Updating {exec_name} in 5 seconds..."
            sleep 5
            echo "Killing program {exec_name}..."
            pkill -f {exec_name}
            sleep 3
            echo "Copying..."
            cp -R "{update_folder}/"* "{root_folder}/"
            echo "Update completed. Restarting {exec_name}..."
            open "{root_folder}/{exec_name}"
            """
            # Save it to a shell script
            script_file = utils.sub_file(Folder.TEMP, "update.sh")
            with open(script_file, "w", encoding='utf-8') as f:
                f.write(cmd)
            os.chmod(script_file, 0o755)  # Make the script executable
            
            # Execute the script in a new Terminal window
            subprocess.Popen(["open", "-a", "Terminal.app", script_file])
            
        else:
            # not supported
            pass
