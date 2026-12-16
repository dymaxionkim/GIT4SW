import os
import sys
import subprocess
import re
import datetime
import json
import git
import threading
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from git_provider import (
    GitHubProvider, GiteaProvider, create_provider, detect_provider,
    parse_remote_url, load_config_for_token
)

# Set Git/GCM environment variables at process startup to ensure zero interactive GUI dialogs/prompts
os.environ["GCM_INTERACTIVE"] = "never"
os.environ["GIT_TERMINAL_PROMPT"] = "0"

# Config file path - can be overridden by the application
_config_file_path = "config.json"

def set_config_file_path(path):
    """Set the config file path for global functions."""
    global _config_file_path
    _config_file_path = os.path.abspath(path)

def get_config_file_path():
    """Get the current config file path."""
    return _config_file_path

def _load_config_simple(config_paths=None):
    if config_paths is None:
        config_paths = [get_config_file_path(), "config.json"]
    for cp in config_paths:
        if os.path.exists(cp):
            try:
                with open(cp, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
    return {}


def get_configured_git_exe(default="git"):
    """Return the git executable configured in config.json, or `default` if unset/missing."""
    config = _load_config_simple()
    git_path = config.get("git_path")
    if git_path and os.path.exists(git_path):
        return git_path
    return default


def get_configured_git_lfs_exe():
    """Return the git-lfs executable configured in config.json, or None if unset/missing."""
    config = _load_config_simple()
    lfs_path = config.get("git-lfs_path")
    if lfs_path and os.path.exists(lfs_path):
        return lfs_path
    return None


# Directories this process prepended to PATH for the configured git/git-lfs executables.
# Tracked so a config change can remove stale entries instead of accumulating them.
_managed_path_dirs = set()

# Track the GIT_PYTHON_GIT_EXECUTABLE value we set so a config change can restore
# whatever the user's environment originally had instead of clobbering it.
_GIT_EXEC_ENV = "GIT_PYTHON_GIT_EXECUTABLE"
_UNSET = object()
_original_git_exec_env = _UNSET
_managed_git_exec_env = False


def _set_managed_git_exec_env(path):
    global _original_git_exec_env, _managed_git_exec_env
    if not _managed_git_exec_env:
        _original_git_exec_env = os.environ.get(_GIT_EXEC_ENV, _UNSET)
    os.environ[_GIT_EXEC_ENV] = path
    _managed_git_exec_env = True


def _clear_managed_git_exec_env():
    global _original_git_exec_env, _managed_git_exec_env
    if not _managed_git_exec_env:
        return
    if _original_git_exec_env is _UNSET:
        os.environ.pop(_GIT_EXEC_ENV, None)
    else:
        os.environ[_GIT_EXEC_ENV] = _original_git_exec_env
    _original_git_exec_env = _UNSET
    _managed_git_exec_env = False


def _path_entry_norm(path):
    if not path:
        return ""
    try:
        return os.path.normcase(os.path.normpath(os.path.abspath(path)))
    except Exception:
        return str(path).lower()


def _reset_managed_path_entries():
    global _managed_path_dirs
    if not _managed_path_dirs:
        return
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    kept = [p for p in parts if _path_entry_norm(p) not in _managed_path_dirs]
    os.environ["PATH"] = os.pathsep.join(kept)
    _managed_path_dirs = set()


def _prepend_path_dir(dir_path):
    if not dir_path:
        return
    target = _path_entry_norm(dir_path)
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    if any(_path_entry_norm(p) == target for p in parts):
        return
    os.environ["PATH"] = os.pathsep.join([dir_path] + parts)
    _managed_path_dirs.add(target)


def _warn_if_executable_resolution_differs(name, configured_path, config_key):
    """Warn when PATH resolves `name` to a different executable than the configured one."""
    resolved = shutil.which(name)
    if not resolved:
        print(
            f"Warning: configured {config_key} '{configured_path}' is not resolvable as '{name}' via PATH.",
            flush=True,
        )
        return
    if _path_entry_norm(resolved) != _path_entry_norm(configured_path):
        print(
            f"Warning: {config_key} is '{configured_path}', but PATH resolves '{name}' to '{resolved}'.",
            flush=True,
        )


def _get_provider_from_url(remote_url):
    config = _load_config_simple()
    return detect_provider(remote_url, config)


active_processes = set()
active_processes_lock = threading.Lock()

def register_process(proc):
    with active_processes_lock:
        active_processes.add(proc)

def deregister_process(proc):
    with active_processes_lock:
        active_processes.discard(proc)

def terminate_all_processes():
    terminated = []
    with active_processes_lock:
        for proc in list(active_processes):
            try:
                proc.terminate()
                terminated.append(proc.pid)
            except Exception:
                pass
    return terminated


def cleanup_git_temp_files(repo_path):
    git_dir = os.path.join(repo_path, '.git')
    if not os.path.isdir(git_dir):
        return

    temp_dirs = [
        'rebase-apply',
        'rebase-merge',
        'sequencer',
    ]
    temp_files = [
        'INDEX_LOCK',
        'HEAD.lock',
        'config.lock',
        'MERGE_HEAD',
        'MERGE_MSG',
        'MERGE_MODE',
        'CHERRY_PICK_HEAD',
        'REVERT_HEAD',
        'REVERT_MSG',
        'SQUASH_MSG',
        'ORIG_HEAD',
        'AUTO_MERGE',
        'COMMIT_EDITMSG',
        'FETCH_HEAD',
        'TAG_EDITMSG',
        'BISECT_HEAD',
        'BISECT_START',
        'BISECT_LOG',
        'BISECT_RUN',
        'PACKDISPATCH',
        'SERVER_HEAD',
        'gc.log',
        'gc.pid',
    ]

    # Remove known temporary directories
    for d in temp_dirs:
        dpath = os.path.join(git_dir, d)
        if os.path.isdir(dpath):
            try:
                shutil.rmtree(dpath)
            except Exception:
                pass

    # Remove known temporary files
    for f in temp_files:
        fpath = os.path.join(git_dir, f)
        if os.path.isfile(fpath):
            try:
                os.remove(fpath)
            except Exception:
                pass

    # Remove ALL .lock files recursively anywhere under .git/
    for root, dirs, files in os.walk(git_dir):
        for f in files:
            if f.endswith('.lock'):
                try:
                    os.remove(os.path.join(root, f))
                except Exception:
                    pass


def check_token_access(token, remote_url):
    if not token or not remote_url:
        return False
    provider = _get_provider_from_url(remote_url)
    return provider.check_token_access(token, remote_url)


_cached_github_username = None
_cached_github_username_lock = threading.Lock()

_cached_token_username = {}
_cached_token_username_lock = threading.Lock()

def get_token_username_for_url(token, remote_url):
    global _cached_token_username
    if not token:
        return None
        
    cache_key = (token, remote_url)
    with _cached_token_username_lock:
        if cache_key in _cached_token_username:
            return _cached_token_username[cache_key]
        
        provider = _get_provider_from_url(remote_url) if remote_url else GitHubProvider()
        username = provider.get_username(token, remote_url)
        if username:
            _cached_token_username[cache_key] = username
            return username
            
    return None

def get_token_username(token):
    return get_token_username_for_url(token, None)


def optimize_credentials_for_path(repo_path):
    if not repo_path:
        repo_path = os.path.abspath(".")
    
    git_dir = os.path.join(repo_path, ".git")
    if not os.path.exists(git_dir):
        return

    python_path = sys.executable.replace("\\", "/")
    
    config_path = get_config_file_path()
    if not os.path.exists(config_path):
        config_path = os.path.join(repo_path, "config.json")
        if not os.path.exists(config_path):
            config_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "config.json"))
            
    if not os.path.exists(config_path):
        return

    config_abs_path = os.path.abspath(config_path).replace("\\", "/")

    token = ""
    config = {}
    try:
        with open(config_abs_path, "r", encoding="utf-8") as f:
            config = json.load(f)
            token = config.get("git_token", "") or config.get("github_token", "")
            token = token.strip()
    except Exception:
        pass

    git_exe = "git"
    custom_git = config.get("git_path")
    if custom_git and os.path.exists(custom_git):
        git_exe = custom_git

    def run_simple_git(cmd):
        env = os.environ.copy()
        env["GCM_INTERACTIVE"] = "never"
        env["GIT_TERMINAL_PROMPT"] = "0"
        res = subprocess.run([git_exe] + cmd, cwd=repo_path, capture_output=True, text=True, errors="ignore", env=env)
        return res.returncode, res.stdout.strip(), res.stderr.strip()

    code, remote_url, _ = run_simple_git(["remote", "get-url", "origin"])
    if code != 0 or not remote_url:
        return

    provider = detect_provider(remote_url, config)
    credential_host = provider.get_credential_host(remote_url)

    if not credential_host:
        return

    try:
        legacy_helper = os.path.join(git_dir, "git_helper.py")
        if os.path.exists(legacy_helper):
            os.remove(legacy_helper)
            print("DEBUG (global): Removed legacy git_helper.py from .git directory.")
    except Exception as e:
        print(f"DEBUG (global): Failed to remove legacy helper: {e}")

    try:
        code_helper, current_helper, _ = run_simple_git(["config", "--local", "credential.helper"])
        if code_helper == 0 and current_helper:
            run_simple_git(["config", "--local", "--unset-all", "credential.helper"])
            print("DEBUG (global): Cleared local credential.helper to keep config clean.")
    except Exception as ce:
        print(f"DEBUG (global): Failed to unset local credential helper: {ce}")

    if "@" in remote_url:
        match = re.match(r'^(https?://)([^@]+)@(.*)$', remote_url, re.IGNORECASE)
        if match:
            prefix, _, rest = match.groups()
            cleaned_url = f"{prefix}{rest}"
            run_simple_git(["remote", "set-url", "origin", cleaned_url])
            print(f"DEBUG (global): Cleaned remote URL to {cleaned_url}")

    if token:
        username = get_token_username_for_url(token, remote_url)
        if username:
            try:
                _, curr_https_user, _ = run_simple_git(["config", "--local", f"credential.https://{credential_host}.username"])
                _, curr_user, _ = run_simple_git(["config", "--local", "credential.username"])
                if curr_https_user != username or curr_user != username:
                    run_simple_git(["config", "--local", f"credential.https://{credential_host}.username", username])
                    run_simple_git(["config", "--local", "credential.username", username])
                    print(f"DEBUG (global): Forcefully configured .git/config username to {username}")
            except Exception as e:
                print(f"DEBUG (global): Failed to config username in .git/config: {e}")
    else:
        code_un, current_user, _ = run_simple_git(["config", "user.name"])
        if code_un != 0 or not current_user:
            code_un, current_user, _ = run_simple_git(["config", "--global", "user.name"])
        if code_un != 0 or not current_user:
            try:
                current_user = os.getlogin()
            except Exception:
                current_user = ""
                
        fallback_user = current_user.strip()
        if fallback_user:
            try:
                _, curr_https_user, _ = run_simple_git(["config", "--local", f"credential.https://{credential_host}.username"])
                _, curr_user, _ = run_simple_git(["config", "--local", "credential.username"])
                if curr_https_user != fallback_user or curr_user != fallback_user:
                    run_simple_git(["config", "--local", f"credential.https://{credential_host}.username", fallback_user])
                    run_simple_git(["config", "--local", "credential.username", fallback_user])
                    print(f"DEBUG (global): Corrected GCM credential username to {fallback_user}")
            except Exception as e:
                print(f"DEBUG (global): Failed to config GCM credential: {e}")



def run_git_subprocess(cmd_args, cwd, check=True):
    args = list(cmd_args)
    config = {}

    if args and os.path.basename(args[0]).lower() in ("git", "git.exe"):
        network_cmds = {
            "fetch", "pull", "push", "clone", "ls-remote", "lock", "unlock", "locks",
            "checkout", "merge", "reset", "checkout-index", "switch", "restore"
        }
        if any(cmd in args for cmd in network_cmds):
            try:
                optimize_credentials_for_path(cwd)
            except Exception as e:
                print(f"DEBUG: Failed to optimize credentials in run_git_subprocess: {e}")

        try:
            config_path = get_config_file_path()
            if not os.path.exists(config_path):
                config_path = os.path.join(cwd, "config.json") if cwd else "config.json"
                if not os.path.exists(config_path):
                    config_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "config.json"))

            if os.path.exists(config_path):
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                    git_path = config.get("git_path")
                    if git_path and os.path.exists(git_path):
                        args[0] = git_path
        except Exception:
            pass

    try:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        root_helper = os.path.join(script_dir, "git_helper.py")
        if not os.path.exists(root_helper):
            helper_code = """import os
import sys

def main():
    if len(sys.argv) < 2 or sys.argv[1] != 'get':
        return
    
    allowed_hosts = set()
    hosts_env = os.environ.get('GIT4SW_GIT_HOSTS', '').strip()
    if hosts_env:
        for h in hosts_env.split(','):
            h = h.strip().lower()
            if h:
                allowed_hosts.add(h)
                if ':' in h:
                    allowed_hosts.add(h.split(':', 1)[0])
    if not allowed_hosts:
        allowed_hosts.add('github.com')
    
    matched = False
    for line in sys.stdin:
        stripped = line.strip()
        if stripped.startswith('host='):
            host_val = stripped.split('=', 1)[1].strip().lower()
            host_no_port = host_val.split(':', 1)[0]
            if host_val in allowed_hosts or host_no_port in allowed_hosts:
                matched = True
                break
    
    if matched:
        token = os.environ.get('GIT4SW_TOKEN', '').strip()
        if token:
            print("username=x-access-token")
            print(f"password={token}")

if __name__ == '__main__':
    main()
"""
            with open(root_helper, "w", encoding="utf-8") as f:
                f.write(helper_code)
    except Exception as e:
        print(f"DEBUG (global): Failed to auto-create root git_helper.py: {e}")

    env = os.environ.copy()
    env["GCM_INTERACTIVE"] = "never"
    env["GIT_TERMINAL_PROMPT"] = "0"

    try:
        token = config.get("git_token", "") or config.get("github_token", "")
        token = token.strip()

        if token:
            env["GIT4SW_TOKEN"] = token
            
            # Compute credential hosts from remote URL, config gitea_url, and command args
            git_hosts = set()
            try:
                res = subprocess.run(
                    [args[0] if os.path.basename(args[0]).lower() in ("git", "git.exe") else "git",
                     "remote", "get-url", "origin"],
                    cwd=cwd, capture_output=True, text=True, errors="ignore",
                    env={**os.environ, "GCM_INTERACTIVE": "never", "GIT_TERMINAL_PROMPT": "0"}
                )
                if res.returncode == 0 and res.stdout.strip():
                    remote_url = res.stdout.strip()
                    provider = detect_provider(remote_url, config)
                    cred_host = provider.get_credential_host(remote_url)
                    if cred_host:
                        git_hosts.add(cred_host.lower())
            except Exception:
                pass

            try:
                gitea_cfg_url = config.get("gitea_url", "").strip()
                if gitea_cfg_url:
                    provider = detect_provider(gitea_cfg_url, config)
                    cred_host = provider.get_credential_host(gitea_cfg_url)
                    if cred_host:
                        git_hosts.add(cred_host.lower())
            except Exception:
                pass

            try:
                from urllib.parse import urlparse
                for arg in args:
                    if isinstance(arg, str) and (arg.startswith("http://") or arg.startswith("https://")):
                        parsed = urlparse(arg)
                        h = parsed.netloc
                        if "@" in h:
                            h = h.split("@")[-1]
                        if ":" in h:
                            h = h.split(":")[0]
                        if h:
                            git_hosts.add(h.lower())
            except Exception:
                pass
            
            # Always include github.com as fallback
            git_hosts.add("github.com")
            env["GIT4SW_GIT_HOSTS"] = ",".join(sorted(git_hosts))
            
            if args and os.path.basename(args[0]).lower() in ("git", "git.exe"):
                network_cmds = {
                    "fetch", "pull", "push", "clone", "ls-remote", "lock", "unlock", "locks",
                    "checkout", "merge", "reset", "checkout-index", "switch", "restore"
                }
                if any(cmd in args for cmd in network_cmds):
                    script_dir = os.path.dirname(os.path.abspath(__file__))
                    helper_path = os.path.join(script_dir, "git_helper.py").replace("\\", "/")
                    python_path = sys.executable.replace("\\", "/")
                    helper_val = f'!"{python_path}" "{helper_path}"'
                    
                    args.insert(1, f"credential.helper={helper_val}")
                    args.insert(1, "-c")
                    args.insert(1, "credential.helper=")
                    args.insert(1, "-c")
    except Exception as e:
        print(f"DEBUG (global): Failed to parse token and inject helper args: {e}")

    proc = subprocess.Popen(
        args,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
        errors="ignore"
    )
    register_process(proc)
    try:
        stdout, stderr = proc.communicate()
    finally:
        deregister_process(proc)

    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, args, output=stdout, stderr=stderr)
    return proc.returncode, stdout, stderr


def parse_lfs_pointer_errors(err_str):
    files = []
    lines = err_str.splitlines()
    found_marker = False
    for line in lines:
        if "should have been a pointer" in line or "should have been pointers" in line:
            found_marker = True
            if ":" in line:
                after_colon = line.split(":", 1)[1].strip()
                if after_colon:
                    files.append(after_colon)
            continue
        if found_marker:
            stripped = line.strip()
            if not stripped:
                continue
            if line.startswith('\t') or line.startswith('   ') or line.startswith('  '):
                files.append(stripped)
            else:
                break
    return files


# ---------------------------------------------------------------------------
# App-internal backup folder
# ---------------------------------------------------------------------------
# GIT4SW writes conflict / diff scratch copies into "<repo>/.backup/".  They are
# local working files and must never be tracked, so every code path that lists
# or stages files filters this folder out.

BACKUP_DIR_NAME = ".backup"
BACKUP_IGNORE_LINES = (".backup/", "**/.backup/")


def is_backup_path(path):
    """True when `path` lives inside an app-internal .backup folder (any depth)."""
    if not path:
        return False
    parts = str(path).replace("\\", "/").split("/")
    return any(part.lower() == BACKUP_DIR_NAME for part in parts if part)


class MergeConflictError(Exception):
    """Raised when git merge results in one or more conflicts."""
    def __init__(self, message, conflicted_files):
        super().__init__(message)
        self.conflicted_files = conflicted_files  # list of relative file paths


class GitService:
    def __init__(self, repo_path, config_path=None):
        self.repo_path = os.path.abspath(repo_path)
        self.git_path = None
        self.git_lfs_path = None
        self.provider = GitHubProvider()
        if config_path:
            set_config_file_path(config_path)
        self._load_config_paths()
        self._apply_git_paths()
        self.repo = None
        self._repo_lock = threading.Lock()
        self._default_branch_cached = None
        self.last_purged_backups = []
        self._load_repo()

        # Keep the app-internal .backup folder out of Git from the very first run,
        # including repositories created/cloned before the ignore rule existed.
        try:
            if self.repo is not None:
                self.ensure_backup_ignored()
        except Exception as e:
            print(f"DEBUG: Failed to enforce .backup ignore rule on load: {e}")
    
    def _load_config_paths(self):
        config_path = get_config_file_path()
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                    self.git_path = config.get("git_path")
                    self.git_lfs_path = config.get("git-lfs_path")
                    self.provider = create_provider(config)
            except Exception as e:
                print(f"Error loading config paths in GitService: {e}")
        
    def _apply_git_paths(self):
        # Drop entries injected by a previous configuration so config changes do not
        # leave stale git/git-lfs directories at the front of PATH.
        _reset_managed_path_entries()

        if self.git_lfs_path and os.path.exists(self.git_lfs_path):
            _prepend_path_dir(os.path.dirname(self.git_lfs_path))
            _warn_if_executable_resolution_differs("git-lfs", self.git_lfs_path, "git-lfs_path")
        elif self.git_lfs_path:
            print(
                f"Warning: configured git-lfs_path not found: {self.git_lfs_path}. "
                "Falling back to git-lfs from PATH.",
                flush=True,
            )

        if self.git_path and os.path.exists(self.git_path):
            # Keep GitPython and child processes on the configured executable.
            _set_managed_git_exec_env(os.path.abspath(self.git_path))
            try:
                git.refresh(path=self.git_path)
            except Exception as e:
                print(f"Error refreshing git path in GitPython: {e}")
                
            git_dir = os.path.dirname(self.git_path)
            _prepend_path_dir(git_dir)
            _warn_if_executable_resolution_differs("git", self.git_path, "git_path")
        else:
            if self.git_path:
                print(
                    f"Warning: configured git_path not found: {self.git_path}. "
                    "Falling back to git from PATH.",
                    flush=True,
                )
            # Let GitPython resolve git from PATH again instead of keeping a stale path.
            _clear_managed_git_exec_env()
            try:
                git.refresh()
            except Exception:
                pass

    def _load_repo(self):
        with self._repo_lock:
            try:
                self.repo = git.Repo(self.repo_path)
            except Exception:
                self.repo = None

    def _run_lfs_cmd(self, args, check=True):
        """Runs a Git CLI command for LFS operations (locks, pull, push) which GitPython doesn't natively wrap cleanly."""
        cmd_args = list(args)
        if cmd_args and cmd_args[0] == "git" and self.git_path and os.path.exists(self.git_path):
            cmd_args[0] = self.git_path

        try:
            _, stdout, stderr = run_git_subprocess(cmd_args, self.repo_path, check=check)
            return stdout.rstrip()
        except subprocess.CalledProcessError as e:
            err_msg = e.stderr.strip() if e.stderr else str(e)
            # Recover from Git LFS lock cache corruption (parallel lfs commands can corrupt lockcache.db)
            if 'lockcache' in err_msg.lower():
                lockcache_path = os.path.join(self.repo_path, '.git', 'lfs', 'lockcache.db')
                if os.path.exists(lockcache_path):
                    try:
                        os.remove(lockcache_path)
                    except Exception:
                        pass
                try:
                    _, stdout, stderr = run_git_subprocess(cmd_args, self.repo_path, check=check)
                    return stdout.rstrip()
                except subprocess.CalledProcessError as e2:
                    err_msg2 = e2.stderr.strip() if e2.stderr else str(e2)
                    raise RuntimeError(f"Git CLI command {' '.join(cmd_args)} failed: {err_msg2}")
                except FileNotFoundError:
                    raise RuntimeError("Git CLI is not installed or not found on system PATH.")
            raise RuntimeError(f"Git CLI command {' '.join(cmd_args)} failed: {err_msg}")
        except FileNotFoundError:
            raise RuntimeError("Git CLI is not installed or not found on system PATH.")

    def _clear_lock_cache(self):
        """Remove the Git LFS lock cache to prevent corruption errors from concurrent lfs operations."""
        lockcache_path = os.path.join(self.repo_path, '.git', 'lfs', 'lockcache.db')
        if os.path.exists(lockcache_path):
            try:
                os.remove(lockcache_path)
            except Exception:
                pass

    def detect_default_branch(self):
        """Detects the default branch name for this repository.

        Checks local branches for 'main' or 'master' in order of preference.
        Falls back to 'main' if neither exists.
        Result is cached per GitService instance.
        """
        if self._default_branch_cached:
            return self._default_branch_cached

        try:
            if self.repo:
                branches = [b.name for b in self.repo.branches]
                if "main" in branches:
                    self._default_branch_cached = "main"
                    return "main"
                if "master" in branches:
                    self._default_branch_cached = "master"
                    return "master"
        except Exception:
            pass

        self._default_branch_cached = "main"
        return "main"

    def is_git_repo(self):
        """Checks if the directory is a valid git repository."""
        with self._repo_lock:
            if self.repo is not None:
                try:
                    git_dir = self.repo.git_dir
                    if git_dir and os.path.isdir(git_dir):
                        return True
                except Exception:
                    pass
                self.repo = None

            try:
                self.repo = git.Repo(self.repo_path)
            except Exception:
                self.repo = None
            return self.repo is not None

    # -- app-internal .backup folder -------------------------------------
    def ensure_backup_ignored(self):
        """Guarantee that `.backup/` is never tracked by Git.

        The pattern is written to the workspace `.gitignore` (so the whole team
        inherits it) and to the repository-local exclude file (a safety net that
        works even when `.gitignore` is not committed or gets reverted).
        Existing rules are left untouched. Returns True when a file was updated.
        """
        if not self.is_git_repo():
            return False

        changed = False

        # 1) Workspace .gitignore (tracked, shared with the team).
        gitignore_path = os.path.join(self.repo_path, ".gitignore")
        try:
            existing = ""
            if os.path.exists(gitignore_path):
                with open(gitignore_path, "r", encoding="utf-8", errors="ignore") as f:
                    existing = f.read()
            present = {line.strip() for line in existing.splitlines()}
            missing = [line for line in BACKUP_IGNORE_LINES if line not in present]
            if missing:
                block = "" if (not existing or existing.endswith("\n")) else "\n"
                block += "\n# GIT4SW: app-internal backup folder (never commit)\n"
                block += "\n".join(missing) + "\n"
                with open(gitignore_path, "a", encoding="utf-8") as f:
                    f.write(block)
                changed = True
        except Exception as e:
            print(f"DEBUG: Failed to add .backup rule to .gitignore: {e}")

        # 2) Repository-local exclude file (never committed).
        try:
            exclude_arg = self._run_lfs_cmd(["git", "rev-parse", "--git-path", "info/exclude"]).strip()
            exclude_path = exclude_arg.replace("/", os.sep)
            if exclude_path and not os.path.isabs(exclude_path):
                exclude_path = os.path.join(self.repo_path, exclude_path)
            if exclude_path:
                exclude_path = os.path.normpath(exclude_path)
                existing = ""
                if os.path.exists(exclude_path):
                    with open(exclude_path, "r", encoding="utf-8", errors="ignore") as f:
                        existing = f.read()
                present = {line.strip() for line in existing.splitlines()}
                missing = [line for line in BACKUP_IGNORE_LINES if line not in present]
                if missing:
                    os.makedirs(os.path.dirname(exclude_path), exist_ok=True)
                    block = "" if (not existing or existing.endswith("\n")) else "\n"
                    block += "\n# GIT4SW: app-internal backup folder\n"
                    block += "\n".join(missing) + "\n"
                    with open(exclude_path, "a", encoding="utf-8") as f:
                        f.write(block)
                    changed = True
        except Exception as e:
            print(f"DEBUG: Failed to add .backup rule to the local exclude file: {e}")

        return changed

    def purge_tracked_backups(self):
        """Remove already committed `.backup` entries from the Git index.

        The files stay on disk (they are local scratch copies); the removal is
        staged so the next commit drops them from the repository. Returns the
        workspace-relative paths that were untracked.
        """
        self.last_purged_backups = []
        if not self.is_git_repo():
            return []

        try:
            out = self._run_lfs_cmd(["git", "-c", "core.quotepath=false", "ls-files"])
        except Exception as e:
            print(f"DEBUG: Failed to list tracked files while purging .backup: {e}")
            return []

        tracked = []
        for line in out.splitlines():
            rel = line.strip().replace("\\", "/")
            if not rel:
                continue
            if rel.startswith('"') and rel.endswith('"'):
                rel = rel[1:-1]
                try:
                    import codecs
                    b, _ = codecs.escape_decode(bytes(rel, "utf-8"))
                    rel = b.decode("utf-8").replace("\\", "/")
                except Exception:
                    pass
            if is_backup_path(rel):
                tracked.append(rel)

        if not tracked:
            return []

        for i in range(0, len(tracked), 100):
            chunk = tracked[i:i + 100]
            try:
                self._run_lfs_cmd(["git", "rm", "--cached", "--ignore-unmatch", "--"] + chunk)
            except Exception as e:
                print(f"DEBUG: Failed to untrack .backup file(s) {chunk[:3]}: {e}")

        self.last_purged_backups = tracked
        return tracked

    def stage_for_commit(self, file_paths, log=None):
        """Stage workspace-relative paths for a commit.

        `.backup` scratch paths are always skipped and previously committed
        `.backup` entries are dropped from the index, so uploads can never
        re-introduce them. Returns (added, removed, skipped_backup).
        """
        if not self.is_git_repo():
            raise RuntimeError("Not a git repository.")

        purged = self.purge_tracked_backups()
        if purged and log:
            try:
                log(f"🧹 Removed {len(purged)} .backup file(s) from Git tracking.", "warning")
            except Exception:
                pass

        candidates = []
        skipped = []
        seen = set()
        for fp in file_paths or []:
            rel = str(fp).replace("\\", "/")
            while rel.startswith("./"):
                rel = rel[2:]
            rel = rel.lstrip("/")
            if not rel or rel in seen:
                continue
            seen.add(rel)
            if is_backup_path(rel):
                skipped.append(rel)
                continue
            candidates.append(rel)

        files_to_add = []
        files_to_rm = []
        for rel in candidates:
            abs_path = os.path.join(self.repo_path, *rel.split("/"))
            if os.path.exists(abs_path):
                files_to_add.append(rel)
            else:
                files_to_rm.append(rel)

        chunk_size = 100
        for i in range(0, len(files_to_add), chunk_size):
            self._run_lfs_cmd(["git", "add", "--"] + files_to_add[i:i + chunk_size])
        for i in range(0, len(files_to_rm), chunk_size):
            self._run_lfs_cmd(["git", "rm", "--ignore-unmatch", "--"] + files_to_rm[i:i + chunk_size])

        return files_to_add, files_to_rm, skipped

    def clone_repository(self, remote_url):
        """Clones a remote repository into self.repo_path."""
        parent_dir = os.path.dirname(self.repo_path)
        if not os.path.exists(parent_dir):
            os.makedirs(parent_dir, exist_ok=True)
            
        cmd_args = ["git", "clone", remote_url, self.repo_path]
        if self.git_path and os.path.exists(self.git_path):
            cmd_args[0] = self.git_path

        try:
            _, stdout, stderr = run_git_subprocess(cmd_args, parent_dir, check=True)
            self._load_repo()
            return stdout.strip()
        except subprocess.CalledProcessError as e:
            err_msg = e.stderr.strip() if e.stderr else str(e)
            raise RuntimeError(f"Git clone failed: {err_msg}")
        except FileNotFoundError:
            raise RuntimeError("Git CLI is not installed or not found on system PATH.")

    def initialize_repository(self, remote_url=None):
        """Initializes a new git repository, configures LFS for SolidWorks, and adds remote."""
        if not self.is_git_repo():
            git.Repo.init(self.repo_path)
            self._load_repo()
            
        # Configure LFS via subprocess
        try:
            self._run_lfs_cmd(["git", "lfs", "install"])
        except Exception:
            raise RuntimeError("Git LFS is not installed on system. Please install Git LFS first.")

        # Create/Update .gitattributes
        gitattributes_path = os.path.join(self.repo_path, ".gitattributes")
        sw_rules = [
            "*.sldprt filter=lfs diff=lfs merge=lfs -text lockable\n",
            "*.sldasm filter=lfs diff=lfs merge=lfs -text lockable\n",
            "*.slddrw filter=lfs diff=lfs merge=lfs -text lockable\n"
        ]
        
        existing_content = ""
        if os.path.exists(gitattributes_path):
            with open(gitattributes_path, "r", encoding="utf-8") as f:
                existing_content = f.read()

        rules_to_add = []
        for rule in sw_rules:
            ext = rule.split()[0]
            if ext not in existing_content:
                rules_to_add.append(rule)

        if rules_to_add:
            with open(gitattributes_path, "a", encoding="utf-8") as f:
                f.writelines(rules_to_add)

        # Create/Update .gitignore
        gitignore_path = os.path.join(self.repo_path, ".gitignore")
        ignore_rules = [
            "# SolidWorks temporary files\n",
            "~$*\n",
            "*.tmp\n",
            "*.sldlfp\n",
            "*.sldprt.tmp\n",
            "*.sldasm.tmp\n"
        ]
        
        existing_ignore = ""
        if os.path.exists(gitignore_path):
            with open(gitignore_path, "r", encoding="utf-8") as f:
                existing_ignore = f.read()
                
        ignore_to_add = []
        for r in ignore_rules:
            if r.strip() not in existing_ignore:
                ignore_to_add.append(r)
                
        if ignore_to_add:
            with open(gitignore_path, "a", encoding="utf-8") as f:
                f.writelines(ignore_to_add)

        # Never track the app-internal .backup folder in newly created repositories.
        try:
            self.ensure_backup_ignored()
        except Exception as e:
            print(f"DEBUG: Failed to add .backup ignore rule on init: {e}")

        # Commit initial configurations
        try:
            self.repo.index.add([".gitattributes", ".gitignore"])
            author = git.Actor('SolidWorks Designer', 'designer@example.com')
            self.repo.index.commit("Initialize GIT4SW configuration", author=author, committer=author)
        except Exception:
            pass

        if remote_url:
            self.set_remote(remote_url)

    def set_remote(self, remote_url):
        """Sets or updates the remote 'origin' URL."""
        if not self.is_git_repo():
            return
        try:
            if "origin" in self.repo.remotes:
                self.repo.delete_remote("origin")
            self.repo.create_remote("origin", remote_url)
        except Exception:
            pass

    def get_remote_url(self):
        """Gets the remote 'origin' URL, if configured."""
        if not self.is_git_repo():
            return ""
        try:
            return self.repo.remote("origin").url
        except Exception:
            return ""

    def get_correct_filepath_casing(self, file_path):
        """
        Returns the exact case-sensitive relative path as it exists in the Git repository 
        or on disk, to prevent casing mismatches on Windows.
        """
        # Normalize slashes first
        rel_path = os.path.relpath(os.path.join(self.repo_path, file_path), self.repo_path).replace("\\", "/")
        rel_path_lower = rel_path.lower()
        
        # 1. Try to find it in the git index first (most accurate for Git/LFS)
        if self.repo:
            try:
                for entry in self.repo.index.entries:
                    entry_path = entry[0]
                    if entry_path.lower() == rel_path_lower:
                        return entry_path
            except Exception:
                pass
                
        # 2. Fallback: Search the filesystem to match casing of directories and filename
        parts = rel_path.split('/')
        current_dir = self.repo_path
        corrected_parts = []
        for part in parts:
            if not part:
                continue
            part_lower = part.lower()
            matched = part
            try:
                if os.path.isdir(current_dir):
                    for name in os.listdir(current_dir):
                        if name.lower() == part_lower:
                            matched = name
                            break
            except Exception:
                pass
            corrected_parts.append(matched)
            current_dir = os.path.join(current_dir, matched)
            
        return "/".join(corrected_parts)

    @staticmethod
    def _unquote_git_path(path):
        """Unquote C-escaped paths returned by Git CLI when core.quotepath is triggered."""
        if path.startswith('"') and path.endswith('"'):
            inner = path[1:-1]
            try:
                import codecs
                b, _ = codecs.escape_decode(bytes(inner, "utf-8"))
                return b.decode("utf-8")
            except Exception:
                return inner
        return path

    def get_status(self, locks=None):
        """
        Scans workspace directory files and merges Git status with LFS lock status.
        """
        if not self.is_git_repo():
            return []

        # 1. Fetch LFS locks if not provided
        if locks is None:
            locks = self.get_lfs_locks()
        locks_lower = {k.lower().replace("\\", "/"): v for k, v in locks.items()}

        # 2. Get status via git status --porcelain
        changed_files = {}
        try:
            status_out = self._run_lfs_cmd(["git", "-c", "core.quotepath=false", "status", "--porcelain", "-u"])
            for line in status_out.splitlines():
                if len(line) >= 3:
                    status_code = line[:2]
                    filepath = line[3:].strip().replace("\\", "/")
                    if (status_code.startswith("R") or status_code.startswith("C")) and " -> " in filepath:
                        filepath = filepath.split(" -> ", 1)[1].strip()
                    if "\t" in filepath:
                        filepath = filepath.split("\t")[0].replace("\\", "/")
                    filepath = self._unquote_git_path(filepath).replace("\\", "/")

                    if is_backup_path(filepath):
                        continue

                    is_unmerged = status_code in {'DD', 'AA', 'UU', 'AU', 'UD', 'UA', 'DU'}
                    if is_unmerged:
                        is_new = False
                        is_deleted = False
                        is_mod = True
                    else:
                        is_new = "?" in status_code or status_code.startswith("A")
                        is_deleted = "D" in status_code
                        is_mod = any(c in status_code for c in "MRTC") and not status_code.startswith("A") and not is_deleted
                    
                    if is_new:
                        changed_files[filepath] = "untracked"
                    elif is_deleted:
                        changed_files[filepath] = "deleted"
                    elif is_mod:
                        changed_files[filepath] = "modified"
        except Exception:
            pass

        changed_lower = {k.lower(): v for k, v in changed_files.items()}
            
        sw_files = []
        try:
            cmd_args = ["git", "-c", "core.quotepath=false", "ls-files", "-co", "--exclude-standard"]
            ls_out = self._run_lfs_cmd(cmd_args)
            for line in ls_out.splitlines():
                line = line.strip()
                if not line:
                    continue
                rel_path = self._unquote_git_path(line).replace("\\", "/")
                # .backup/ is app-internal scratch space and must never appear in the
                # File Manager list, even if some files were tracked before it was
                # added to .gitignore. Exclude the directory at any nesting level.
                if is_backup_path(rel_path):
                    continue
                ext = os.path.splitext(rel_path)[1].lower()
                if ext in [".sldprt", ".sldasm", ".slddrw"]:
                    rel_path_lower = rel_path.lower()
                    status_desc = changed_lower.get(rel_path_lower, 'unmodified')

                    full_path = os.path.join(self.repo_path, rel_path)
                    if os.path.exists(full_path) or status_desc == 'deleted':
                        lock_info = locks_lower.get(rel_path_lower)
                        locked = lock_info is not None
                        locked_by = lock_info['owner'] if locked else None
                        is_our_lock = lock_info['is_ours'] if locked else False
                        
                        sw_files.append({
                            'file': rel_path,
                            'type': ext,
                            'status': status_desc,
                            'locked': locked,
                            'locked_by': locked_by,
                            'is_our_lock': is_our_lock
                        })
        except Exception as e:
            print(f"Error querying files with git ls-files: {e}")
                     
        return sw_files

    def get_lfs_locks(self):
        """Retrieves active LFS locks using git lfs locks command line."""
        locks = {}
        if not self.is_git_repo():
            return locks
        remote_url = self.get_remote_url()
        if not remote_url:
            return locks
        try:
            locks_out = self._run_lfs_cmd(["git", "lfs", "locks"])
            if not locks_out:
                return locks
                
            # Compile all possible candidate usernames representing "me" to check lock ownership
            candidates = set()
            
            # 1. Parse git config --list (local + global + system) to gather all possible username configs
            try:
                config_out = self._run_lfs_cmd(["git", "config", "--list"])
                for line in config_out.splitlines():
                    if "=" in line:
                        key, val = line.split("=", 1)
                        key = key.strip().lower()
                        val = val.strip().lower()
                        if key == "user.name" and val:
                            candidates.add(val)
                        elif key == "user.email" and val:
                            if "@" in val:
                                prefix = val.split("@")[0].strip()
                                if prefix:
                                    candidates.add(prefix)
                        elif "username" in key and val:
                            candidates.add(val)
            except Exception as e:
                print(f"DEBUG (locks): Failed to parse git config --list: {e}")
                
            # 2. Local config reader user.name/email (as backup)
            try:
                git_name = self.repo.config_reader().get_value("user", "name", default="")
                if git_name:
                    candidates.add(git_name.strip().lower())
            except Exception:
                pass
            try:
                git_email = self.repo.config_reader().get_value("user", "email", default="")
                if git_email and "@" in git_email:
                    email_prefix = git_email.split("@")[0].strip().lower()
                    if email_prefix:
                        candidates.add(email_prefix)
            except Exception:
                pass

            # 3. Environment variables
            for env_var in ["USERNAME", "USER", "GITHUB_USER", "GITHUB_USERNAME"]:
                val = os.environ.get(env_var)
                if val:
                    candidates.add(val.strip().lower())
                    
            # 4. OS login name
            try:
                candidates.add(os.getlogin().strip().lower())
            except Exception:
                pass

            # 5. Token username
            try:
                config_path = get_config_file_path()
                if not os.path.exists(config_path):
                    config_path = os.path.join(self.repo_path, "config.json")
                    if not os.path.exists(config_path):
                        config_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "config.json"))
                
                if os.path.exists(config_path):
                    import json
                    with open(config_path, "r", encoding="utf-8") as f:
                        config = json.load(f)
                        token = config.get("git_token", "") or config.get("github_token", "")
                        token = token.strip()
                        if token:
                            token_user = get_token_username_for_url(token, remote_url)
                            if token_user:
                                candidates.add(token_user.strip().lower())
            except Exception as e:
                print(f"DEBUG (locks): Failed to resolve token username: {e}")

            for line in locks_out.splitlines():
                line = line.strip()
                if not line:
                    continue
                parts = re.split(r'\t|\s{2,}', line)
                if len(parts) >= 2:
                    file_path = parts[0].strip().replace("\\", "/")
                    owner_info = parts[1].strip()
                    owner_name = re.sub(r'\s*\(ID:.*$', '', owner_info).strip()
                    owner_name_lower = owner_name.lower()
                    
                    # Lock is ours if the lock owner matches our candidate names exactly,
                    # or if the lock owner contains our candidate names (minimum length 3)
                    is_ours = False
                    for c in candidates:
                        if not c:
                            continue
                        if c == owner_name_lower:
                            is_ours = True
                            break
                        if len(c) >= 3 and (c in owner_name_lower or owner_name_lower in c):
                            is_ours = True
                            break
                        
                    locks[file_path] = {
                        'owner': owner_name,
                        'is_ours': is_ours
                    }
        except Exception as e:
            print(f"Error fetching locks: {e}")
        return locks

    def lock_file(self, file_path):
        """Locks a file using git lfs lock."""
        self._clear_lock_cache()
        rel_path = self.get_correct_filepath_casing(file_path)
        return self._run_lfs_cmd(["git", "lfs", "lock", rel_path])

    def unlock_file(self, file_path, force=False):
        """Unlocks a file using git lfs unlock."""
        self._clear_lock_cache()
        rel_path = self.get_correct_filepath_casing(file_path)
        args = ["git", "lfs", "unlock", rel_path]
        if force:
            args.append("--force")
        return self._run_lfs_cmd(args)

    def _batch_lfs_operation(self, file_paths, action, max_workers=10, force=False):
        """Process multiple LFS lock/unlock operations in parallel using ThreadPoolExecutor."""
        # Clear lock cache before batch operations to prevent corruption from concurrent git lfs processes
        self._clear_lock_cache()
        rel_paths = [self.get_correct_filepath_casing(fp) for fp in file_paths]

        def _process_single(rel_path):
            try:
                if action == "lock":
                    result = self._run_lfs_cmd(["git", "lfs", "lock", rel_path])
                elif action == "unlock":
                    args = ["git", "lfs", "unlock", rel_path]
                    if force:
                        args.append("--force")
                    result = self._run_lfs_cmd(args)
                else:
                    return rel_path, False, f"Invalid action: {action}"
                return rel_path, True, result
            except Exception as e:
                return rel_path, False, str(e)

        results = []
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_path = {executor.submit(_process_single, p): p for p in rel_paths}
            for future in as_completed(future_to_path):
                results.append(future.result())
        return results

    def batch_lock_files(self, file_paths, max_workers=10):
        """Lock multiple files in parallel."""
        return self._batch_lfs_operation(file_paths, "lock", max_workers=max_workers)

    def batch_unlock_files(self, file_paths, max_workers=10, force=False):
        """Unlock multiple files in parallel."""
        return self._batch_lfs_operation(file_paths, "unlock", max_workers=max_workers, force=force)

    def sync_pull(self):
        """Sync pull remote repository (performs fetch + rebase via subprocess for robustness)."""
        if not self.get_remote_url():
            return "No remote server configured. Sync skipped."
        branch = self.get_current_branch()
        if not branch:
            raise RuntimeError("Cannot sync/pull because you are not currently on a branch (detached HEAD).")
        res = self._run_lfs_cmd(["git", "pull", "origin", branch, "--rebase"])
        self._load_repo()
        return res

    def save_version(self, file_paths, commit_message):
        """Stages specified files, creates a commit using GitPython, and pushes via subprocess."""
        if not self.is_git_repo():
            raise RuntimeError("Not a git repository.")
            
        if not file_paths:
            raise ValueError("No files selected to save.")
            
        rel_paths = []
        for fp in file_paths:
            rel_path = self.get_correct_filepath_casing(fp)
            rel_paths.append(rel_path)
            
        try:
            files_to_add, files_to_rm, skipped_backups = self.stage_for_commit(rel_paths)
            if skipped_backups and not files_to_add and not files_to_rm:
                raise RuntimeError(
                    "The selected file(s) live inside the app-internal .backup folder "
                    "and can never be committed."
                )
        except Exception as e:
            raise RuntimeError(f"Failed to stage/remove files: {e}")
            
        try:
            name = "SolidWorks Designer"
            email = "designer@example.com"
            try:
                reader = self.repo.config_reader()
                name = reader.get_value("user", "name", default="SolidWorks Designer")
                email = reader.get_value("user", "email", default="designer@example.com")
            except Exception:
                pass
            author = git.Actor(name, email)
            import git.exc
            try:
                self.repo.index.commit(commit_message, author=author, committer=author)
            except git.exc.HookExecutionError as e:
                if "post-commit" in str(e):
                    # post-commit hook failure is ignored since the commit is already created
                    pass
                else:
                    raise
        except Exception as e:
            raise RuntimeError(f"Commit failed: {e}")
            
        if self.get_remote_url():
            try:
                branch = self._run_lfs_cmd(["git", "branch", "--show-current"])
                if not branch:
                    branch = self.detect_default_branch()
                self._run_lfs_cmd(["git", "push", "origin", branch])
            except Exception as e:
                raise RuntimeError(f"Successfully saved locally, but server upload failed: {e}")

    @staticmethod
    def split_commit_message(message):
        """Split a full Git commit message into (first_line_summary, remaining_description)."""
        raw = (message or "").strip()
        if not raw:
            return "", ""
        lines = raw.splitlines()
        summary = lines[0].strip()
        body_lines = lines[1:]
        while body_lines and not body_lines[0].strip():
            body_lines.pop(0)
        description = "\n".join(line.rstrip() for line in body_lines).strip()
        return summary, description

    def get_files_head_oids(self, rel_paths):
        """Batch-resolve HEAD content identifiers ('lfs_<sha256>' or 'blob_<sha1>') for rel_paths.

        Uses two Git CLI calls (ls-tree + cat-file --batch) so calling across many files is
        thread-safe and orders of magnitude faster than per-file GitPython tree lookups.
        Returns {rel_path_lower: oid_str} for files present in HEAD.
        """
        result = {}
        if not rel_paths or not self.is_git_repo():
            return result

        target_lower = {
            str(p).replace("\\", "/").lstrip("./").lower()
            for p in rel_paths
            if p
        }
        if not target_lower:
            return result

        try:
            ls_out = self._run_lfs_cmd(
                ["git", "-c", "core.quotepath=false", "ls-tree", "-r", "-l", "HEAD"],
                check=False,
            )
        except Exception:
            return result

        if not ls_out:
            return result

        small_blobs = []
        for line in ls_out.splitlines():
            if "\t" not in line:
                continue
            meta, raw_path = line.split("\t", 1)
            parts = meta.split()
            if len(parts) < 4 or parts[1] != "blob":
                continue
            path_norm = self._unquote_git_path(raw_path).replace("\\", "/").lower()
            if path_norm not in target_lower:
                continue
            sha = parts[2]
            try:
                size = int(parts[3])
            except ValueError:
                size = 256
            if size < 256:
                small_blobs.append((path_norm, sha))
            else:
                result[path_norm] = f"blob_{sha}"

        if small_blobs:
            unique_shas = list(dict.fromkeys(sha for _, sha in small_blobs))
            sha_to_oid = {}
            git_exe = self.git_path if (self.git_path and os.path.exists(self.git_path)) else "git"
            kwargs = {}
            if sys.platform == "win32":
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = subprocess.SW_HIDE
                kwargs["startupinfo"] = si
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

            try:
                batch_input = ("\n".join(unique_shas) + "\n").encode("utf-8")
                res = subprocess.run(
                    [git_exe, "cat-file", "--batch"],
                    input=batch_input,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    cwd=self.repo_path,
                    **kwargs,
                )
                if res.returncode == 0 and res.stdout:
                    raw = res.stdout
                    idx = 0
                    total_len = len(raw)
                    while idx < total_len:
                        nl = raw.find(b"\n", idx)
                        if nl == -1:
                            break
                        header = raw[idx:nl].decode("utf-8", errors="ignore").strip()
                        idx = nl + 1
                        hparts = header.split()
                        if len(hparts) < 2:
                            continue
                        obj_sha = hparts[0]
                        if hparts[1] == "missing" or len(hparts) < 3:
                            continue
                        try:
                            obj_size = int(hparts[2])
                        except ValueError:
                            break
                        payload = raw[idx:idx + obj_size]
                        idx += obj_size
                        if idx < total_len and raw[idx:idx + 1] == b"\n":
                            idx += 1

                        resolved_oid = f"blob_{obj_sha}"
                        if payload.startswith(b"version https://git-lfs.github.com/spec/v1"):
                            pointer_text = payload.decode("utf-8", errors="ignore")
                            for pline in pointer_text.splitlines():
                                pline = pline.strip()
                                if pline.startswith("oid sha256:"):
                                    oid = pline.split("oid sha256:", 1)[1].strip()
                                    if oid:
                                        resolved_oid = f"lfs_{oid}"
                                    break
                        sha_to_oid[obj_sha] = resolved_oid
            except Exception:
                pass

            for path_norm, sha in small_blobs:
                result[path_norm] = sha_to_oid.get(sha, f"blob_{sha}")

        return result

    def get_file_head_oid(self, rel_path):
        """Return a stable content identifier for HEAD:<rel_path> ('lfs_<sha256>' or 'blob_<sha1>'),
        or None if the file does not exist in HEAD."""
        if not rel_path:
            return None
        norm_key = str(rel_path).replace("\\", "/").lstrip("./").lower()
        return self.get_files_head_oids([rel_path]).get(norm_key)

    def extract_head_version_to_file(self, rel_path, dest_path):
        """Extract HEAD:<rel_path> to dest_path, automatically smudging Git LFS pointers."""
        if not self.is_git_repo():
            raise RuntimeError("Not a git repository.")
        norm_rel = self.get_correct_filepath_casing(rel_path).replace("\\", "/")
        git_exe = self.git_path if (self.git_path and os.path.exists(self.git_path)) else "git"

        kwargs = {}
        if sys.platform == "win32":
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = subprocess.SW_HIDE
            kwargs["startupinfo"] = si
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        res = subprocess.run(
            [git_exe, "show", f"HEAD:{norm_rel}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=self.repo_path,
            **kwargs,
        )
        if res.returncode != 0:
            raise RuntimeError(f"git show HEAD:{norm_rel} failed: {res.stderr.decode('utf-8', errors='replace')}")

        data = res.stdout
        if data.startswith(b"version https://git-lfs"):
            env = os.environ.copy()
            if self.git_lfs_path and os.path.exists(self.git_lfs_path):
                lfs_dir = os.path.dirname(self.git_lfs_path)
                env["PATH"] = f"{lfs_dir}{os.pathsep}{env.get('PATH', '')}"
            res_smudge = subprocess.run(
                [git_exe, "lfs", "smudge"],
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.repo_path,
                env=env,
                **kwargs,
            )
            if res_smudge.returncode == 0 and res_smudge.stdout:
                data = res_smudge.stdout
            else:
                raise RuntimeError(
                    f"git lfs smudge failed for {norm_rel}: "
                    f"{res_smudge.stderr.decode('utf-8', errors='replace')}"
                )

        parent_dir = os.path.dirname(dest_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        with open(dest_path, "wb") as f:
            f.write(data)
        return dest_path

    def get_history(self):
        """Retrieves ALL commits across every branch (local + remote) sorted by time."""
        history = []
        if not self.is_git_repo():
            return history

        try:
            seen = set()
            revs = []
            for ref in self.repo.references:
                revs.append(ref.path)
            try:
                if self.repo.head.is_valid():
                    revs.append("HEAD")
            except Exception:
                pass
                
            if not revs:
                return history

            # Walk commits topological and date ordered
            for commit in self.repo.iter_commits(rev=revs, topo_order=True):
                hexsha = commit.hexsha
                if hexsha in seen:
                    continue
                seen.add(hexsha)
                commit_date = datetime.datetime.fromtimestamp(commit.committed_date).strftime('%Y-%m-%d %H:%M')
                full_msg = commit.message.strip() if commit.message else ""
                summary, description = self.split_commit_message(full_msg)
                history.append({
                    'hash': hexsha[:7],
                    'author': commit.author.name if commit.author else "Unknown",
                    'date': commit_date,
                    'message': full_msg,
                    'summary': summary,
                    'description': description,
                })
        except Exception as e:
            print(f"Error walking commit logs globally: {e}")
            try:
                history = []
                seen = set()
                if self.repo.head.is_valid():
                    for commit in self.repo.iter_commits(topo_order=True):
                        hexsha = commit.hexsha
                        if hexsha in seen:
                            continue
                        seen.add(hexsha)
                        commit_date = datetime.datetime.fromtimestamp(commit.committed_date).strftime('%Y-%m-%d %H:%M')
                        full_msg = commit.message.strip() if commit.message else ""
                        summary, description = self.split_commit_message(full_msg)
                        history.append({
                            'hash': hexsha[:7],
                            'author': commit.author.name if commit.author else "Unknown",
                            'date': commit_date,
                            'message': full_msg,
                            'summary': summary,
                            'description': description,
                        })
            except Exception:
                pass
        return history

    def restore_version(self, commit_hash):
        """Restores repository state to a specific commit hash using git checkout -f."""
        if not self.is_git_repo():
            return
        try:
            self._run_lfs_cmd(["git", "checkout", "-f", commit_hash])
            self._load_repo()
        except Exception as e:
            raise RuntimeError(f"Failed to restore version {commit_hash}: {e}")
        
    def restore_latest(self, branch_name=None):
        """Restores workspace to the latest commit on the current branch or specified branch."""
        if not self.is_git_repo():
            return
        try:
            target_branch = branch_name
            if not target_branch:
                target_branch = self._run_lfs_cmd(["git", "branch", "--show-current"])
            if not target_branch:
                target_branch = self.detect_default_branch()
            
            local_branches = self.get_local_branches()
            if target_branch not in local_branches:
                target_branch = self.detect_default_branch()
                
            self._run_lfs_cmd(["git", "checkout", target_branch])
            self._load_repo()
        except Exception as e:
            try:
                self._run_lfs_cmd(["git", "checkout", self.detect_default_branch()])
                self._load_repo()
            except Exception:
                raise RuntimeError(f"Failed to restore latest: {e}")

    def get_remote_branches(self):
        """Gets list of branches on the remote repository."""
        if not self.is_git_repo() or not self.get_remote_url():
            return self.get_local_branches()
            
        try:
            out = self._run_lfs_cmd(["git", "ls-remote", "--heads", "origin"])
            branches = []
            for line in out.splitlines():
                match = re.search(r"refs/heads/(.+)$", line)
                if match:
                    branches.append(match.group(1))
            return branches if branches else [self.detect_default_branch()]
        except Exception:
            return self.get_local_branches()

    def get_local_branches(self):
        """Gets list of local branches in the repository."""
        if not self.is_git_repo():
            return [self.detect_default_branch()]
        try:
            return [b.name for b in self.repo.branches]
        except Exception:
            try:
                out = self._run_lfs_cmd(["git", "branch"])
                branches = []
                for line in out.splitlines():
                    name = line.replace("*", "").strip()
                    if name:
                        branches.append(name)
                return branches
            except Exception:
                return [self.detect_default_branch()]

    def get_branch_tip_commit(self, branch_name):
        """Returns the commit hash (hex string) of the tip of the specified branch."""
        if not self.is_git_repo():
            return ""
        try:
            return self.repo.commit(branch_name).hexsha
        except Exception:
            pass
        try:
            out = self._run_lfs_cmd(["git", "rev-parse", branch_name])
            return out.strip()
        except Exception:
            return ""

    def get_current_branch(self):
        """Gets the name of the currently checked out branch."""
        if not self.is_git_repo():
            return ""
        try:
            if self.repo.head.is_detached:
                return ""
            return self.repo.active_branch.name
        except Exception:
            try:
                branch = self._run_lfs_cmd(["git", "branch", "--show-current"])
                return branch if branch else ""
            except Exception:
                return ""

    def get_branches_containing_commit(self, commit_hash):
        """Returns a list of local branch names containing the specified commit hash."""
        if not self.is_git_repo():
            return []
        try:
            out = self._run_lfs_cmd(["git", "branch", "--contains", commit_hash])
            branches = []
            for line in out.splitlines():
                name = line.replace("*", "").strip()
                if name and not name.startswith("("):
                    branches.append(name)
            return branches
        except Exception:
            return []

    def clean_fake_modified_files(self):
        """
        Scans modified files in status, hashes them, and checks if they match the Git index.
        If they match, runs 'git checkout --' to discard the false-positive modification status.
        Supports both regular Git blobs (SHA-1) and Git LFS pointer blobs (SHA-256 + size).
        """
        if not self.is_git_repo():
            return
            
        import hashlib
        
        try:
            status_out = self._run_lfs_cmd(["git", "-c", "core.quotepath=false", "status", "--porcelain"])
            fake_clean_list = []
            
            for line in status_out.splitlines():
                if len(line) >= 3 and line[0] == ' ' and line[1] == 'M':
                    filepath = line[3:].strip()
                    if filepath.startswith('"') and filepath.endswith('"'):
                        filepath = filepath[1:-1]
                        try:
                            import codecs
                            b, _ = codecs.escape_decode(bytes(filepath, "utf-8"))
                            filepath = b.decode("utf-8")
                        except Exception:
                            pass
                    filepath_norm = filepath.replace("\\", "/")

                    if is_backup_path(filepath_norm):
                        continue

                    abs_path = os.path.join(self.repo_path, filepath_norm)
                    if not os.path.exists(abs_path):
                        continue
                        
                    try:
                        entry = self.repo.index.entries.get((filepath_norm, 0))
                        if entry is None:
                            continue
                        index_hash = entry.hexsha
                    except Exception as ie:
                        print(f"DEBUG: Failed to get index entry for {filepath_norm}: {ie}")
                        continue

                    is_same = False
                    try:
                        # Check if index blob is a small LFS pointer (< 256 bytes)
                        blob_obj = self.repo.odb.info(entry.binsha)
                        if blob_obj and blob_obj.size < 256:
                            raw_stream = self.repo.odb.stream(entry.binsha).read()
                            if raw_stream.startswith(b"version https://git-lfs.github.com/spec/v1"):
                                pointer_text = raw_stream.decode("utf-8", errors="ignore")
                                lfs_sha256 = None
                                lfs_size = None
                                for pline in pointer_text.splitlines():
                                    pline = pline.strip()
                                    if pline.startswith("oid sha256:"):
                                        lfs_sha256 = pline.split("oid sha256:", 1)[1].strip()
                                    elif pline.startswith("size "):
                                        try:
                                            lfs_size = int(pline.split("size ", 1)[1].strip())
                                        except ValueError:
                                            pass
                                if lfs_sha256 and lfs_size is not None:
                                    disk_size = os.path.getsize(abs_path)
                                    if disk_size == lfs_size:
                                        sha256 = hashlib.sha256()
                                        with open(abs_path, "rb") as f:
                                            while True:
                                                chunk = f.read(1024 * 1024)
                                                if not chunk:
                                                    break
                                                sha256.update(chunk)
                                        if sha256.hexdigest() == lfs_sha256:
                                            is_same = True
                                continue_regular = False
                            else:
                                continue_regular = True
                        else:
                            continue_regular = True

                        if continue_regular:
                            disk_size = os.path.getsize(abs_path)
                            if blob_obj is None or disk_size == blob_obj.size:
                                sha1 = hashlib.sha1()
                                sha1.update(f"blob {disk_size}\0".encode("utf-8"))
                                with open(abs_path, "rb") as f:
                                    while True:
                                        chunk = f.read(1024 * 1024)
                                        if not chunk:
                                            break
                                        sha1.update(chunk)
                                if sha1.hexdigest() == index_hash:
                                    is_same = True
                    except Exception as he:
                        print(f"DEBUG: Failed to hash {filepath_norm}: {he}")
                        continue
                        
                    if is_same:
                        print(f"DEBUG: Fake modification detected for {filepath_norm}. Index: {index_hash}")
                        fake_clean_list.append(filepath_norm)
            
            if fake_clean_list:
                print(f"DEBUG: Automatically clearing fake modifications for: {fake_clean_list}")
                chunk_size = 100
                for i in range(0, len(fake_clean_list), chunk_size):
                    batch = fake_clean_list[i:i + chunk_size]
                    try:
                        self._run_lfs_cmd(["git", "checkout", "--"] + batch)
                    except Exception as ce:
                        print(f"DEBUG: Failed to auto-clear batch {batch}: {ce}")
                         
        except Exception as e:
            print(f"DEBUG: Error in clean_fake_modified_files: {e}")

    def switch_branch(self, branch_name, force=False):
        """Switches (checkouts) to the specified branch using git command line to ensure LFS filters run."""
        if not self.is_git_repo():
            return
        try:
            if not force:
                self.clean_fake_modified_files()
                
            if self.get_remote_url():
                try:
                    self._run_lfs_cmd(["git", "fetch", "origin"])
                except Exception as fe:
                    print(f"Warning: git fetch origin failed: {fe}")
            cmd = ["git", "checkout"]
            if force:
                cmd.append("-f")
            cmd.append(branch_name)
            self._run_lfs_cmd(cmd)
            self._load_repo()
        except Exception as e:
            raise RuntimeError(f"Failed to switch branch: {e}")

    def checkout_and_reset_branch(self, branch_name, commit_hash):
        """Switches to the specified branch and resets it hard to the target commit hash."""
        if not self.is_git_repo():
            return
        try:
            self._run_lfs_cmd(["git", "checkout", "-f", branch_name])
            self._run_lfs_cmd(["git", "reset", "--hard", commit_hash])
            self._load_repo()
        except Exception as e:
            raise RuntimeError(f"Failed to checkout and reset branch {branch_name} to {commit_hash}: {e}")

    def discard_changes(self, file_paths):
        """Discards local modifications to the specified files."""
        if not self.is_git_repo():
            raise RuntimeError("Not a git repository.")
        if not file_paths:
            return
            
        tracked = []
        untracked = []
        for fp in file_paths:
            rel_path = self.get_correct_filepath_casing(fp)
            abs_path = os.path.join(self.repo_path, rel_path)
            
            is_tracked = False
            try:
                is_tracked = (rel_path, 0) in self.repo.index.entries
            except Exception:
                pass
                
            if is_tracked:
                tracked.append(rel_path)
            else:
                untracked.append(rel_path)
                
        # Batch checkout tracked files in chunks to avoid Windows command-line length limit
        chunk_size = 100
        for i in range(0, len(tracked), chunk_size):
            self._run_lfs_cmd(["git", "checkout", "--"] + tracked[i:i + chunk_size])
            
        # Delete untracked files individually
        for rel_path in untracked:
            abs_path = os.path.join(self.repo_path, rel_path)
            if os.path.exists(abs_path):
                try:
                    os.remove(abs_path)
                except Exception as e:
                    raise RuntimeError(f"Failed to delete untracked file {rel_path}: {e}")
        self._load_repo()

    def delete_workspace_files(self, rel_paths, force=False):
        """Deletes files from the working tree and stages the deletion in Git.

        - Tracked files are removed with ``git rm`` (working tree + index). ``git rm -f``
          is used only when ``force`` is True, so callers must warn the user about
          uncommitted changes before requesting a forced removal.
        - Untracked files are removed from disk only.

        Returns a tuple ``(deleted, failed)`` where ``failed`` is a list of
        ``(rel_path, reason)`` pairs.
        """
        import stat

        deleted = []
        failed = []
        if not rel_paths:
            return deleted, failed
        if not self.is_git_repo():
            raise RuntimeError("Not a git repository.")

        repo_root = os.path.abspath(self.repo_path)
        repo_root_norm = os.path.normcase(repo_root)
        tracked_plain = []
        tracked_force = []
        untracked = []

        for raw_path in rel_paths:
            try:
                rel_path = self.get_correct_filepath_casing(raw_path)
            except Exception:
                rel_path = str(raw_path).replace("\\", "/")
            abs_path = os.path.abspath(os.path.join(repo_root, rel_path))
            norm_abs = os.path.normcase(abs_path)
            try:
                if os.path.commonpath([repo_root_norm, norm_abs]) != repo_root_norm:
                    failed.append((rel_path, "Path is outside the repository"))
                    continue
            except ValueError:
                failed.append((rel_path, "Invalid path"))
                continue

            try:
                is_tracked = (rel_path, 0) in self.repo.index.entries
            except Exception:
                is_tracked = False

            if is_tracked:
                # Files that exist only in the index (staged but never committed)
                # need a forced removal even when the working-tree edits are intact.
                if force or not self._is_in_head(rel_path):
                    tracked_force.append(rel_path)
                else:
                    tracked_plain.append(rel_path)
            else:
                untracked.append(rel_path)

        # Tracked files: git rm removes both the index entry and the working tree file.
        chunk_size = 100
        for tracked_paths, needs_force in ((tracked_plain, False), (tracked_force, True)):
            rm_cmd = ["git", "rm", "-f", "--ignore-unmatch", "--"] if needs_force else \
                     ["git", "rm", "--ignore-unmatch", "--"]
            for i in range(0, len(tracked_paths), chunk_size):
                chunk = tracked_paths[i:i + chunk_size]
                # Clear read-only flags left by LFS locks so git rm can delete the files.
                for rel_path in chunk:
                    abs_path = os.path.join(repo_root, rel_path)
                    try:
                        if os.path.exists(abs_path):
                            os.chmod(abs_path, os.stat(abs_path).st_mode | stat.S_IWRITE)
                    except Exception:
                        pass
                try:
                    self._run_lfs_cmd(rm_cmd + chunk)
                    deleted.extend(chunk)
                except Exception:
                    # Retry one by one so a single problematic file cannot block the rest.
                    deleted, failed = self._delete_tracked_individually(
                        rm_cmd, chunk, deleted, failed)

        # Untracked files: remove from disk only.
        for rel_path in untracked:
            abs_path = os.path.join(repo_root, rel_path)
            try:
                if os.path.exists(abs_path):
                    try:
                        os.chmod(abs_path, os.stat(abs_path).st_mode | stat.S_IWRITE)
                    except Exception:
                        pass
                    os.remove(abs_path)
                deleted.append(rel_path)
            except Exception as e:
                failed.append((rel_path, str(e)))

        try:
            self._load_repo()
        except Exception:
            pass
        return deleted, failed

    def _delete_tracked_individually(self, rm_cmd, chunk, deleted, failed):
        """Helper for delete_workspace_files: retry ``git rm`` one file at a time."""
        for rel_path in chunk:
            try:
                self._run_lfs_cmd(rm_cmd + [rel_path])
                deleted.append(rel_path)
            except Exception as e:
                failed.append((rel_path, str(e)))
        return deleted, failed

    def _is_in_head(self, rel_path):
        """True when rel_path exists in HEAD (False for staged-new files or no HEAD)."""
        try:
            if not self.repo.head.is_valid():
                return False
            tree = self.repo.head.commit.tree
            return (tree / rel_path) is not None
        except Exception:
            return False

    def get_current_commit_hash(self):
        """Gets the short 7-character hash of the current checked-out commit."""
        if not self.is_git_repo():
            return ""
        try:
            return self.repo.head.commit.hexsha[:7]
        except Exception:
            return ""

    def get_first_commit_info(self):
        """Returns (author_name, formatted_date) of the very first commit in the repository."""
        if not self.is_git_repo():
            return ("", "")
        try:
            out = self._run_lfs_cmd(["git", "log", "--reverse", "--format=%an|%ad", "--date=format:%Y-%m-%d %H:%M"])
            if out:
                first_line = out.strip().splitlines()[0]
                parts = first_line.split("|", 1)
                if len(parts) == 2:
                    return (parts[0], parts[1])
            return ("", "")
        except Exception:
            return ("", "")

    def merge_branch(self, source_branch):
        """Merges the specified source branch into the current branch using git CLI."""
        if not self.is_git_repo():
            raise RuntimeError("Not a git repository.")
        current = self.get_current_branch()
        if current == source_branch:
            raise ValueError(f"Already on branch '{source_branch}'. Nothing to merge.")
        try:
            result = self._run_lfs_cmd(["git", "merge", source_branch, "--no-edit"])
            self._load_repo()
            return result
        except Exception as e:
            err_str = str(e)
            conflicted = self.get_merge_conflicts()
            if conflicted or "conflict" in err_str.lower() or "pointer" in err_str.lower():
                lfs_files = parse_lfs_pointer_errors(err_str)
                resolved_conflicts = conflicted if conflicted else lfs_files
                if not resolved_conflicts:
                    resolved_conflicts = [err_str]
                raise MergeConflictError(
                    f"Merge conflict occurred while merging branch '{source_branch}'.",
                    resolved_conflicts
                )
            raise RuntimeError(f"Merge failed: {err_str}")

    def get_merge_conflicts(self):
        """Returns a list of file paths that currently have merge conflicts."""
        try:
            return list(self.repo.index.unmerged_blobs().keys())
        except Exception:
            try:
                result = self._run_lfs_cmd(
                    ["git", "diff", "--name-only", "--diff-filter=U"],
                    check=False
                )
                files = [f.strip() for f in result.strip().splitlines() if f.strip()]
                if files:
                    return files
            except Exception:
                pass
            return []

    def resolve_merge_conflicts(self, strategy, files):
        """Resolves conflicts by choosing one side for all conflicted files."""
        if not files:
            return ""
        for f in files:
            self._run_lfs_cmd(["git", "checkout", f"--{strategy}", "--", f])
            self._run_lfs_cmd(["git", "add", f])
        result = self._run_lfs_cmd(["git", "commit", "--no-edit"])
        self._load_repo()
        return result

    def resolve_conflicts_and_commit(self, source_branch, resolutions):
        """Resolves existing merge conflicts using the given resolutions dictionary and commits to finalize the merge."""
        if not self.is_git_repo():
            raise RuntimeError("Not a git repository.")
        try:
            conflicts = self.get_merge_conflicts()
            if conflicts:
                for f in conflicts:
                    res = resolutions.get(f, "ours")
                    if res == "ours":
                        self._run_lfs_cmd(["git", "checkout", "--ours", "--", f])
                    else:
                        self._run_lfs_cmd(["git", "checkout", "--theirs", "--", f])
                    self._run_lfs_cmd(["git", "add", f])
                
                self._run_lfs_cmd(["git", "commit", "-m", f"Merge branch '{source_branch}' (resolved conflicts)"])
            self._load_repo()
        except Exception as e:
            self.abort_merge()
            raise RuntimeError(f"Conflict resolution/commit failed: {e}")

    def abort_merge(self):
        """Aborts an in-progress merge and restores the pre-merge state."""
        try:
            self._run_lfs_cmd(["git", "merge", "--abort"])
        except Exception:
            pass
        self._load_repo()

    def check_merge_conflicts(self, target_ref):
        """Returns a list of conflicted files if target_ref were to be merged into HEAD.
        Returns empty list if there are no conflicts.
        """
        if not self.is_git_repo():
            return []
        
        cmd_args = ["git", "merge-tree", "--write-tree", "--name-only", "HEAD", target_ref]
        if self.git_path and os.path.exists(self.git_path):
            cmd_args[0] = self.git_path
            
        try:
            returncode, stdout, stderr = run_git_subprocess(cmd_args, self.repo_path, check=False)
            # If exit code is 0, no conflicts
            if returncode == 0:
                return []
                
            # If exit code is non-zero, let's parse stdout
            lines = stdout.strip().split("\n")
            if len(lines) <= 1:
                return []
                
            conflicted_files = []
            for line in lines[1:]:
                line = line.strip()
                if not line:
                    break
                if line.startswith("Auto-merging") or line.startswith("CONFLICT"):
                    break
                conflicted_files.append(line)
            return conflicted_files
        except Exception:
            return []

    def merge_branch_with_resolutions(self, source_branch, resolutions):
        """Merges specified source branch and resolves conflicts using the given resolutions dictionary."""
        if not self.is_git_repo():
            raise RuntimeError("Not a git repository.")
        try:
            # 1. Start merge (use check=False to let it go into conflict state)
            self._run_lfs_cmd(["git", "merge", source_branch, "--no-edit"], check=False)
            
            # 2. Check if we actually have conflicts in the repo
            conflicts = self.get_merge_conflicts()
            if conflicts:
                for f in conflicts:
                    res = resolutions.get(f, "ours") # default to ours
                    if res == "ours":
                        self._run_lfs_cmd(["git", "checkout", "--ours", "--", f])
                    else:
                        self._run_lfs_cmd(["git", "checkout", "--theirs", "--", f])
                    self._run_lfs_cmd(["git", "add", f])
                
                # 3. Finalize merge commit
                self._run_lfs_cmd(["git", "commit", "-m", f"Merge branch '{source_branch}' (resolved conflicts)"])
            
            self._load_repo()
        except Exception as e:
            # Abort merge if anything failed
            self.abort_merge()
            raise RuntimeError(f"Merge with resolutions failed: {e}")

    def sync_pull_clean(self):
        """Fetches and merges origin/<branch> assuming no conflicts."""
        if not self.get_remote_url():
            return "No remote server configured. Sync skipped."
        branch = self.get_current_branch()
        if not branch:
            raise RuntimeError("Cannot sync/pull because you are not currently on a branch (detached HEAD).")
            
        self._run_lfs_cmd(["git", "fetch", "origin"])
        try:
            res = self._run_lfs_cmd(["git", "merge", f"origin/{branch}", "--no-edit"])
            self._load_repo()
            return res
        except Exception as e:
            err_str = str(e)
            conflicted = self.get_merge_conflicts()
            if conflicted or "conflict" in err_str.lower() or "pointer" in err_str.lower():
                lfs_files = parse_lfs_pointer_errors(err_str)
                resolved_conflicts = conflicted if conflicted else lfs_files
                if not resolved_conflicts:
                    resolved_conflicts = [err_str]
                raise MergeConflictError(
                    f"Merge conflict occurred while pulling origin/{branch}.",
                    resolved_conflicts
                )
            raise RuntimeError(f"Sync pull failed: {err_str}")

    def sync_pull_with_resolutions(self, resolutions):
        """Fetches and merges origin/<branch> resolving conflicts with the given resolutions."""
        if not self.get_remote_url():
            return "No remote server configured. Sync skipped."
        branch = self.get_current_branch()
        if not branch:
            raise RuntimeError("Cannot sync/pull because you are not currently on a branch (detached HEAD).")
            
        self._run_lfs_cmd(["git", "fetch", "origin"])
        self.merge_branch_with_resolutions(f"origin/{branch}", resolutions)
        return "Sync complete."

    def optimize_credential_helper(self, username):
        if not self.is_git_repo():
            return

        try:
            remote_url = self.get_remote_url()
            if remote_url:
                match = re.match(r'^(https?://)([^@]+)@(.*)$', remote_url, re.IGNORECASE)
                if match:
                    prefix, creds, rest = match.groups()
                    cleaned_url = f"{prefix}{rest}"
                    self.set_remote(cleaned_url)
                    print(f"DEBUG: Cleaned remote URL from {remote_url} to {cleaned_url}")
        except Exception as e:
            print(f"DEBUG: Failed to clean remote URL: {e}")

        try:
            self._run_lfs_cmd(["git", "config", "--local", "--unset-all", "credential.helper"], check=False)
        except Exception:
            pass

        if username:
            remote_url = self.get_remote_url()
            if remote_url:
                provider = detect_provider(remote_url, _load_config_simple())
                domain = provider.get_credential_host(remote_url)
                if not domain:
                    from urllib.parse import urlparse
                    try:
                        parsed = urlparse(remote_url)
                        domain = parsed.netloc
                        if "@" in domain:
                            domain = domain.split("@")[-1]
                        if ":" in domain:
                            domain = domain.split(":")[0]
                    except Exception:
                        pass
                if domain:
                    try:
                        self._run_lfs_cmd(["git", "config", f"credential.https://{domain}.username", username])
                        self._run_lfs_cmd(["git", "config", "credential.username", username])
                        print(f"DEBUG: Configured local credential.https://{domain}.username to {username}")
                    except Exception as e:
                        print(f"DEBUG: Failed to configure local git credentials: {e}")


# ===========================================================================
# SolidWorks template / library / settings repository
# ===========================================================================
# SolidWorks templates, design libraries and user settings are kept in a
# separate Git repository so they can be shared by the whole team.  The local
# clone of that repository is treated as a managed mirror of the remote: it is
# created automatically when missing and is always brought up to date, with the
# remote revision winning whenever a conflict occurs.

DEFAULT_SW_LIBRARY_REPO_URL = "https://github.com/mech-higenmotor/SOLIDWORKS.git"
DEFAULT_SW_LIBRARY_LOCAL_PATH = os.path.normpath(r"D:\github\SOLIDWORKS")


def resolve_sw_library_local_path(config):
    """Return the local clone path of the SolidWorks template/library repository.

    `sw_library_local_path` wins when configured (relative paths are resolved
    against the workspace's parent folder).  When it is empty the documented
    default path is used.
    """
    config = config or {}

    configured = str(config.get("sw_library_local_path") or "").strip()
    if configured:
        expanded = os.path.expandvars(os.path.expanduser(configured))
        if not os.path.isabs(expanded):
            workspace = str(config.get("workspace_path") or "").strip()
            base = os.path.dirname(os.path.normpath(workspace)) if workspace else os.getcwd()
            expanded = os.path.join(base, expanded)
        return os.path.normpath(expanded)

    return DEFAULT_SW_LIBRARY_LOCAL_PATH


class SolidWorksLibraryService:
    """Synchronises the separate SolidWorks template/library/settings repository.

    Guarantees:
      * The repository is cloned automatically when the local folder is missing.
      * Every sync fetches first and pulls the checked-out branch, then merges the
        remote default branch so the published templates/library/settings are
        always present locally.
      * Whenever a merge conflicts - or uncommitted local changes block it - the
        remote revision is preferred automatically (``merge -X theirs``), with a
        hard reset to ``origin/<branch>`` as the final fallback.  Local
        modifications are kept in a Git stash so nothing is silently lost.
    """

    def __init__(self, repo_url, local_path, config_path=None):
        self.repo_url = (repo_url or "").strip()
        if local_path:
            self.local_path = os.path.normpath(os.path.abspath(local_path))
        else:
            self.local_path = ""
        self.config_path = config_path

    # -- basic helpers ---------------------------------------------------
    def is_configured(self):
        return bool(self.repo_url and self.local_path)

    def is_cloned(self):
        if not self.local_path:
            return False
        git_dir = os.path.join(self.local_path, ".git")
        # A missing or half-initialised ".git" folder counts as "not cloned yet".
        return os.path.isdir(git_dir) and os.path.exists(os.path.join(git_dir, "HEAD"))

    def _git(self, args, cwd=None):
        """Run a git command, returning (returncode, stdout, stderr)."""
        if self.config_path:
            set_config_file_path(self.config_path)
        cmd = [get_configured_git_exe()] + list(args)
        return run_git_subprocess(cmd, cwd or self.local_path, check=False)

    def _git_ok(self, args, cwd=None):
        code, out, err = self._git(args, cwd=cwd)
        return code == 0, (out or "").strip(), (err or "").strip()

    def _rev_parse(self, *args):
        ok, out, _ = self._git_ok(["rev-parse", *args])
        return out if ok else ""

    def _is_ancestor(self, ancestor, descendant):
        if not ancestor or not descendant:
            return False
        code, _, _ = self._git(["merge-base", "--is-ancestor", ancestor, descendant])
        return code == 0

    # -- remote / branch resolution --------------------------------------
    def _ensure_origin(self):
        """Point 'origin' at the URL configured in the app."""
        ok, current, _ = self._git_ok(["remote", "get-url", "origin"])
        if ok and current:
            if current == self.repo_url:
                return
            self._git(["remote", "set-url", "origin", self.repo_url])
        else:
            self._git(["remote", "add", "origin", self.repo_url])

    def _remote_default_branch(self):
        """Return the remote's default branch name ('main'/'master'), or ''."""
        candidates = []

        ok, out, _ = self._git_ok(["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"])
        if ok and out:
            candidates.append(out.split("/", 1)[-1])

        candidates.extend(["main", "master"])

        seen = set()
        for name in candidates:
            if not name or name in seen:
                continue
            seen.add(name)
            if self._remote_tip(name):
                return name
        return ""

    def _remote_tip(self, branch_name):
        """Return the commit hash of origin/<branch_name>, or '' when absent."""
        if not branch_name:
            return ""
        return self._rev_parse("--verify", f"origin/{branch_name}^{{commit}}")

    # -- clone / hard reset ----------------------------------------------
    def _remote_is_reachable(self, cwd):
        """Verify that the configured remote repository actually exists."""
        code, out, err = self._git(["ls-remote", "--heads", self.repo_url], cwd=cwd)
        if code == 0:
            return True, out
        return False, (err or out)

    def _clone(self, emit):
        """Clone the remote repository into the configured local path."""
        if not self.local_path:
            raise RuntimeError("SolidWorks library local path is not configured.")

        parent = os.path.dirname(self.local_path) or os.getcwd()
        try:
            os.makedirs(parent, exist_ok=True)
        except Exception as e:
            raise RuntimeError(
                f"Cannot create the SolidWorks library folder '{parent}': {e}"
            )

        if os.path.isdir(self.local_path) and os.listdir(self.local_path):
            raise RuntimeError(
                f"Cannot clone the SolidWorks library repository into '{self.local_path}': "
                "the folder already exists and is not a Git repository. "
                "Please move or empty that folder and try again."
            )

        # Verify that the remote repository really exists (and is reachable with the
        # configured credentials) before touching the local folder.
        emit(f"Checking SolidWorks library repository {self.repo_url} ...")
        reachable, detail = self._remote_is_reachable(parent)
        if not reachable:
            raise RuntimeError(
                f"SolidWorks library repository is not accessible: {self.repo_url}\n{detail}"
            )

        emit(f"Remote repository verified. Cloning into {self.local_path} ...")
        code, out, err = self._git(["clone", self.repo_url, self.local_path], cwd=parent)
        if code != 0:
            raise RuntimeError(
                f"git clone failed for {self.repo_url}: {err or out}"
            )

        self._ensure_origin()
        # Make sure the LFS filters are active for the fresh clone (best effort).
        self._git(["lfs", "install", "--local"])
        emit(f"SolidWorks library repository cloned: {self.local_path}", "success")
        return f"cloned into {self.local_path}"

    # -- merge / discard helpers -----------------------------------------
    def _shelve_local_changes(self, emit, label):
        """Set uncommitted local changes aside so the remote version can be applied."""
        if not self._git_ok(["status", "--porcelain"])[1]:
            return
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        message = f"git4sw-sw-library-{label}-{stamp}"
        code, out, err = self._git(["stash", "push", "--include-untracked", "-m", message])
        if code != 0:
            emit(
                f"Could not stash local changes ({err or out}); discarding them instead.",
                "warning",
            )
            self._git(["reset", "--hard", "HEAD"])
            return
        emit(
            f"Local changes were stashed as '{message}' so the remote version could be applied.",
            "warning",
        )

    def _hard_reset(self, branch, remote_ref):
        """Discard local work and mirror the remote revision (remote wins)."""
        self._git(["merge", "--abort"])
        self._git(["rebase", "--abort"])

        ok, out, err = self._git_ok(["reset", "--hard", remote_ref])
        if not ok:
            raise RuntimeError(f"git reset --hard {remote_ref} failed: {err or out}")

        current = self._rev_parse("--abbrev-ref", "HEAD")
        if branch and current != branch:
            ok, out, err = self._git_ok(["checkout", "-f", "-B", branch, remote_ref])
            if not ok:
                raise RuntimeError(f"git checkout -f -B {branch} failed: {err or out}")

    def _merge_remote(self, remote_ref, label, emit, allow_hard_reset=True):
        """Bring HEAD up to date with `remote_ref`, preferring the remote on conflicts.

        Returns one of: 'up-to-date', 'fast-forward', 'merge-remote-preferred',
        'hard-reset', 'no-remote-branch', 'failed'.
        """
        remote_tip = self._rev_parse("--verify", f"{remote_ref}^{{commit}}")
        if not remote_tip:
            return "no-remote-branch"

        if self._rev_parse("HEAD") == remote_tip:
            return "up-to-date"

        def attempt():
            if self._is_ancestor(self._rev_parse("HEAD"), remote_tip):
                ok, out, err = self._git_ok(["merge", "--ff-only", "--no-edit", remote_ref])
                return ok, out, err, "fast-forward"
            emit(
                f"Local and remote revisions of '{label}' diverged; "
                "merging with the remote version taking precedence.",
                "warning",
            )
            ok, out, err = self._git_ok(["merge", "--no-edit", "-X", "theirs", remote_ref])
            return ok, out, err, "merge-remote-preferred"

        ok, out, err, kind = attempt()
        if not ok:
            # Most likely uncommitted local changes are blocking the merge: set them
            # aside (they stay recoverable via "git stash list") and retry.
            emit(
                f"Updating from '{label}' was blocked ({err or out}). "
                "Setting local modifications aside and preferring the remote version.",
                "warning",
            )
            self._git(["merge", "--abort"])
            self._git(["rebase", "--abort"])
            self._shelve_local_changes(emit, "autosync")
            ok, out, err, kind = attempt()
            if not ok:
                self._git(["merge", "--abort"])
                if not allow_hard_reset:
                    emit(f"Could not merge '{label}' automatically ({err or out}).", "warning")
                    return "failed"
                emit(
                    f"Automatic merge of '{label}' failed ({err or out}); "
                    "resetting the local branch to the remote revision.",
                    "warning",
                )
                self._hard_reset(self._rev_parse("--abbrev-ref", "HEAD"), remote_ref)
                return "hard-reset"

        if self._git_ok(["diff", "--name-only", "--diff-filter=U"])[1]:
            self._git(["merge", "--abort"])
            if not allow_hard_reset:
                emit(f"Unresolved conflicts remained while merging '{label}'.", "warning")
                return "failed"
            emit("Unresolved conflicts detected; taking the remote version.", "warning")
            self._hard_reset(self._rev_parse("--abbrev-ref", "HEAD"), remote_ref)
            return "hard-reset"
        return kind

    # -- public API -------------------------------------------------------
    def sync(self, log=None):
        """Bring the local library repository up to date with the remote.

        Must be called from a background thread when used by the GUI.  `log` is
        an optional ``callable(message, level)`` used for progress messages.
        Returns a short human readable status string.
        """
        def emit(message, level="info"):
            if log:
                try:
                    log(message, level)
                except Exception:
                    pass

        if not self.is_configured():
            return "not configured"

        if not self.is_cloned():
            return self._clone(emit)

        self._ensure_origin()

        emit("Fetching SolidWorks templates/library repository ...")
        ok, out, err = self._git_ok(["fetch", "origin", "--prune", "--tags"])
        if not ok:
            raise RuntimeError(f"git fetch failed for {self.repo_url}: {err or out}")

        default_branch = self._remote_default_branch()
        current = self._rev_parse("--abbrev-ref", "HEAD")
        detached = (not current) or current.upper() == "HEAD"

        if detached:
            if not default_branch:
                return "remote repository has no commits yet"
            emit(f"Detached HEAD detected; switching to the remote branch '{default_branch}' ...")
            ok, out, err = self._git_ok(["checkout", "-f", "-B", default_branch, f"origin/{default_branch}"])
            if not ok:
                self._hard_reset(default_branch, f"origin/{default_branch}")
            head = self._rev_parse("HEAD")
            return f"switched to '{default_branch}' @ {head[:7]} (remote version)"

        branch = current
        if not self._remote_tip(branch) and not default_branch:
            return "remote repository has no commits yet"

        updates = []

        # 1) Plain pull of the branch that is currently checked out.
        branch_tip = self._remote_tip(branch)
        if branch_tip:
            updates.append(
                (branch, self._merge_remote(f"origin/{branch}", branch, emit, allow_hard_reset=True))
            )
        else:
            emit(f"Branch '{branch}' does not exist on the remote; pull skipped.", "info")

        # 2) The remote default branch holds the published templates/library/settings,
        #    so its latest revision is always merged into the working branch as well.
        if default_branch and default_branch != branch:
            default_tip = self._remote_tip(default_branch)
            if default_tip:
                if self._is_ancestor(default_tip, self._rev_parse("HEAD")):
                    updates.append((default_branch, "up-to-date"))
                else:
                    emit(f"Merging the latest '{default_branch}' content into '{branch}' ...")
                    updates.append(
                        (
                            default_branch,
                            self._merge_remote(
                                f"origin/{default_branch}", default_branch, emit, allow_hard_reset=False
                            ),
                        )
                    )

        head = self._rev_parse("HEAD")
        changed = [(name, kind) for name, kind in updates if kind != "up-to-date"]
        if not changed:
            return f"already up-to-date ({branch} @ {head[:7]})"

        parts = []
        for name, kind in changed:
            if kind == "fast-forward":
                parts.append(f"fast-forwarded from origin/{name}")
            elif kind == "merge-remote-preferred":
                parts.append(f"merged origin/{name} (remote preferred)")
            elif kind == "hard-reset":
                parts.append(f"reset to origin/{name} (remote version)")
            elif kind == "failed":
                parts.append(f"could not merge origin/{name}")
            elif kind == "no-remote-branch":
                parts.append(f"origin/{name} missing")
            else:
                parts.append(f"{kind} from origin/{name}")
        return f"{'; '.join(parts)} -> {branch} @ {head[:7]}"

