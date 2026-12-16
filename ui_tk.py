import os
import sys
import copy
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import tkinter.font as tkfont
import threading
import queue
import json
import glob
import ast
import webbrowser
import subprocess
import time
import markdown
from tkinterweb import HtmlFrame

from git_service import (
    GitService,
    MergeConflictError,
    run_git_subprocess,
    get_configured_git_exe,
    SolidWorksLibraryService,
    DEFAULT_SW_LIBRARY_REPO_URL,
    resolve_sw_library_local_path,
    is_backup_path,
)
from git_provider import (
    GitHubProvider, GiteaProvider, create_provider, detect_provider,
    parse_remote_url, load_config_for_token
)
from sw_monitor import SolidWorksMonitorService
from llm_provider import (
    DEFAULT_LLM_CONFIG,
    ensure_prompt_file,
    generate_commit_message,
    test_llm_connection,
    resolve_api_key,
)
from sw_diff_analyzer import BackgroundDiffWorker, build_llm_payload

# IShellItemImageFactory interface definition for CAD thumbnail extraction
try:
    from comtypes import GUID, IUnknown, COMMETHOD, HRESULT
    from ctypes import POINTER
    from ctypes.wintypes import SIZE, UINT, HBITMAP

    class IShellItemImageFactory(IUnknown):
        _case_insensitive_ = True
        _iid_ = GUID('{bcc18b79-ba16-442f-80c4-8a59c30c463b}')
        _idlflags_ = []

    IShellItemImageFactory._methods_ = [
        COMMETHOD([], HRESULT, 'GetImage',
                  (['in'], SIZE, 'size'),
                  (['in'], UINT, 'flags'),
                  (['out'], POINTER(HBITMAP), 'phbm')),
    ]
except Exception:
    IShellItemImageFactory = None


class CustomFileTable(tk.Frame):
    def __init__(self, parent):
        super().__init__(parent, bg="#ffffff")
        
        # Create Treeview
        self.treeview = ttk.Treeview(
            self,
            columns=("path", "status", "solidworks", "locked"),
            show="headings",
            selectmode="extended"
        )
        
        # Create Scrollbar
        self.scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.treeview.yview)
        self.treeview.configure(yscrollcommand=self.scrollbar.set)
        
        # Pack them
        self.treeview.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")
        
        # Set headings
        self.treeview.heading("path", text="File Path", anchor="w")
        self.treeview.heading("status", text="Status", anchor="center")
        self.treeview.heading("solidworks", text="SolidWorks", anchor="center")
        self.treeview.heading("locked", text="Locked", anchor="center")
        
        # Column formatting
        self.treeview.column("path", anchor="w", width=450, minwidth=40, stretch=False)
        self.treeview.column("status", anchor="center", width=120, minwidth=40, stretch=False)
        self.treeview.column("solidworks", anchor="center", width=100, minwidth=40, stretch=False)
        self.treeview.column("locked", anchor="center", width=120, minwidth=40, stretch=False)
        
        # Define Tags for coloring entire row based on extension
        self.treeview.tag_configure("sldprt", foreground="#059669")
        self.treeview.tag_configure("sldasm", foreground="#d97706")
        self.treeview.tag_configure("slddrw", foreground="#2b4de6")
        self.treeview.tag_configure("default_ext", foreground="#7c3aed")
        # Top-level assembly highlight (bold red)
        self.treeview.tag_configure("top_asm", foreground="#dc2626")
        
        # Bind keyboard shortcuts for selecting all items
        self.treeview.bind("<Control-a>", self.select_all_files)
        self.treeview.bind("<Control-A>", self.select_all_files)
        self.treeview.bind("<Control-ae>", self.select_all_files)
        
    def select_all_files(self, event=None):
        self.treeview.selection_set(self.treeview.get_children())
        return "break"

    def get_children(self):
        return self.treeview.get_children()
        
    def delete(self, item_id):
        self.treeview.delete(item_id)
        
    def selection(self):
        return self.treeview.selection()
        
    def item(self, item_id, option=None):
        if option == 'values':
            return self.treeview.item(item_id, 'values')
        if option:
            return self.treeview.item(item_id, option)
        return self.treeview.item(item_id)
        
    def insert(self, parent="", index="end", values=None):
        if not values:
            return ""
        path_val = values[0]
        _, ext = os.path.splitext(path_val)
        ext_lower = ext.lower()
        
        if ext_lower == ".sldprt":
            tag = "sldprt"
        elif ext_lower == ".sldasm":
            tag = "sldasm"
        elif ext_lower == ".slddrw":
            tag = "slddrw"
        else:
            tag = "default_ext"
            
        return self.treeview.insert(parent, index, values=values, tags=(tag,))
        
    def selection_add(self, item_id):
        self.treeview.selection_add(item_id)



class BranchSelectionDialog(tk.Toplevel):
    def __init__(self, parent, branches, default_branch="main"):
        super().__init__(parent)
        self.title("Select Branch")
        self.geometry("380x160")
        self.resizable(False, False)
        self.configure(bg="#f3f4f6")
        self.transient(parent)
        self.grab_set()
        
        self.selected_branch = None
        
        # Sort branches: put default branch first, then alphabetical
        sorted_branches = []
        if default_branch in branches:
            sorted_branches.append(default_branch)
        for b in sorted(branches):
            if b != default_branch:
                sorted_branches.append(b)
                
        lbl = ttk.Label(self, text="The selected version is not contained in the current branch.\nPlease select one of the branches below that contains this version:", 
                        wraplength=340, justify="left", style="TLabel")
        lbl.pack(padx=16, pady=12, fill="x")
        
        self.cb = ttk.Combobox(self, values=sorted_branches, state="readonly")
        self.cb.pack(padx=16, pady=4, fill="x")
        self.cb.set(sorted_branches[0])
        
        btn_frm = ttk.Frame(self, style="TFrame")
        btn_frm.pack(padx=16, pady=16, fill="x")
        
        btn_ok = ttk.Button(btn_frm, text="Select", style="Primary.TButton", command=self.on_ok)
        btn_ok.pack(side="right", padx=(8, 0))
        
        btn_cancel = ttk.Button(btn_frm, text="Cancel", command=self.on_cancel)
        btn_cancel.pack(side="right")
        
        # Center the window relative to parent
        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{x}+{y}")
        
        self.protocol("WM_DELETE_WINDOW", self.on_cancel)
        
    def on_ok(self):
        self.selected_branch = self.cb.get()
        self.destroy()
        
    def on_cancel(self):
        self.selected_branch = None
        self.destroy()


class MultiConflictResolutionDialog(tk.Toplevel):
    def __init__(self, parent, conflicted_files, ours_branch=None, theirs_branch=None, is_pull=False):
        super().__init__(parent)
        self.title("Conflicts")
        self.geometry("600x420")
        self.configure(bg="#f3f4f6")
        self.transient(parent)
        self.grab_set()
        
        self.result = None
        self.temp_resolutions = {}
        
        # Header
        lbl = ttk.Label(self, text="Conflicts detected! Select one or more files and choose a version to adopt:", 
                        wraplength=560, justify="left", style="TLabel", font=("TkDefaultFont", 10, "bold"))
        lbl.pack(padx=16, pady=12, fill="x")
        
        # Listbox Frame
        list_frm = ttk.Frame(self, style="Card.TFrame")
        list_frm.pack(padx=16, pady=4, fill="both", expand=True)
        
        scrollbar = ttk.Scrollbar(list_frm, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        
        # Modern Flat styled Listbox with custom selection colors matching combobox
        self.listbox = tk.Listbox(
            list_frm,
            selectmode="extended",
            yscrollcommand=scrollbar.set,
            bg="#ffffff",
            fg="#1f2937",
            selectbackground="#d1fae5",
            selectforeground="#065f46",
            activestyle="none",
            bd=0,
            highlightthickness=0,
            font="TkDefaultFont"
        )
        for f in conflicted_files:
            self.listbox.insert("end", f)
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.listbox.yview)
        
        # Bind Listbox selection changes to manage Choose button state
        self.listbox.bind("<<ListboxSelect>>", self.on_select_change)
        
        # Control Frame (Combo box + Action buttons)
        control_frm = ttk.Frame(self, style="TFrame")
        control_frm.pack(padx=16, pady=12, fill="x", side="bottom")
        
        lbl_adopt = ttk.Label(control_frm, text="Adopt version from:", style="TLabel")
        lbl_adopt.pack(side="left", padx=(0, 8))
        
        if is_pull:
            self.options = ["local", "remote"]
        else:
            self.options = [ours_branch if ours_branch else "local", theirs_branch if theirs_branch else "remote"]
            
        self.cb_choice = ttk.Combobox(control_frm, state="readonly", values=self.options, width=15)
        self.cb_choice.pack(side="left", padx=(0, 8))
        self.cb_choice.set(self.options[0])
        
        # Buttons aligned horizontally: Choose -> Exit
        self.btn_ok = ttk.Button(control_frm, text="Choose", style="Primary.TButton", command=self.on_ok)
        self.btn_ok.pack(side="left")
        self.btn_ok.state(["disabled"]) # Initially disabled until at least one file is selected
        
        btn_cancel = ttk.Button(control_frm, text="Exit", command=self.on_cancel)
        btn_cancel.pack(side="left", padx=(8, 0))
        
        # Center the window
        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{x}+{y}")
        
        self.protocol("WM_DELETE_WINDOW", self.on_cancel)
        
    def on_select_change(self, event=None):
        if self.listbox.curselection():
            self.btn_ok.state(["!disabled"])
        else:
            self.btn_ok.state(["disabled"])
        
    def on_ok(self):
        selected_indices = self.listbox.curselection()
        if not selected_indices:
            messagebox.showwarning("No Selection", "Please select one or more files from the list to resolve.")
            return
            
        choice = self.cb_choice.get()
        if choice in ("local", self.options[0]):
            res_val = "ours"
        else:
            res_val = "theirs"
            
        selected_files = [self.listbox.get(i) for i in selected_indices]
        for f in selected_files:
            self.temp_resolutions[f] = res_val
            
        # Delete from listbox in reverse order
        for index in sorted(selected_indices, reverse=True):
            self.listbox.delete(index)
            
        if self.listbox.size() == 0:
            self.result = self.temp_resolutions
            self.destroy()
            
    def on_cancel(self):
        self.result = None
        self.destroy()


class FileCommitHistoryDialog(tk.Toplevel):
    def __init__(self, parent, file_rel_path):
        super().__init__(parent)
        self.parent = parent
        self.file_rel_path = file_rel_path
        self.title(f"Commit History - {os.path.basename(file_rel_path)}")
        self.geometry("700x450")
        self.configure(bg="#f3f4f6")
        self.transient(parent)
        self.grab_set()
        
        self.selected_commit = None
        self.cancel_event = threading.Event()
        
        # UI Layout
        # Top Label
        lbl = ttk.Label(self, text=f"File: {file_rel_path}\nSelect a commit to compare with the current version:", 
                        justify="left", style="TLabel", font="TkDefaultFont")
        lbl.pack(padx=16, fill="x", pady=(16, 8))
        
        # Table Container (Frame)
        tbl_frame = ttk.Frame(self, style="TFrame")
        tbl_frame.pack(padx=16, pady=8, fill="both", expand=True)
        
        # Treeview Scrollbar
        self.scrollbar = ttk.Scrollbar(tbl_frame, orient="vertical")
        self.scrollbar.pack(side="right", fill="y")
        
        # Treeview Table
        self.tree = ttk.Treeview(
            tbl_frame,
            columns=("commit", "date", "author", "message"),
            show="headings",
            selectmode="browse",
            yscrollcommand=self.scrollbar.set
        )
        self.scrollbar.config(command=self.tree.yview)
        
        self.tree.heading("commit", text="Commit")
        self.tree.heading("date", text="Date")
        self.tree.heading("author", text="Author")
        self.tree.heading("message", text="Message")
        
        self.tree.column("commit", width=90, minwidth=70, stretch=False, anchor="center")
        self.tree.column("date", width=150, minwidth=120, stretch=False, anchor="center")
        self.tree.column("author", width=100, minwidth=80, stretch=False, anchor="center")
        self.tree.column("message", width=300, minwidth=150, stretch=True)
        
        self.tree.pack(side="left", fill="both", expand=True)
        
        # Tree selection binding
        self.tree.bind("<<TreeviewSelect>>", self.on_selection_change)
        
        # Status / Progress Label
        self.lbl_status = ttk.Label(self, text="Loading commit history...", style="TLabel", font="TkDefaultFont")
        self.lbl_status.pack(padx=16, pady=4, fill="x")
        
        # Bottom Buttons Frame
        btn_frm = ttk.Frame(self, style="TFrame")
        btn_frm.pack(padx=16, pady=16, fill="x", side="bottom")
        
        self.btn_diff = ttk.Button(btn_frm, text="Diff", style="Primary.TButton", command=self.on_diff)
        self.btn_diff.state(["disabled"])
        self.btn_diff.pack(side="right", padx=(8, 0))
        
        self.btn_exit = ttk.Button(btn_frm, text="Exit", command=self.on_exit)
        self.btn_exit.pack(side="right")
        
        # Center the window
        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{x}+{y}")
        
        self.protocol("WM_DELETE_WINDOW", self.on_exit)
        
        # Fetch history in background thread
        self.history_thread = threading.Thread(target=self._fetch_history, daemon=True)
        self.history_thread.start()
        
    def _fetch_history(self):
        try:
            repo = self.parent.git_service.repo
            if not repo:
                raise RuntimeError("Git repository not loaded.")
                
            commit_list = []
            for commit in repo.iter_commits(paths=self.file_rel_path):
                if self.cancel_event.is_set():
                    return
                commit_list.append({
                    "hexsha": commit.hexsha,
                    "short_sha": commit.hexsha[:7],
                    "author": commit.author.name,
                    "date": commit.authored_datetime.strftime("%Y-%m-%d %H:%M:%S") if commit.authored_datetime else "",
                    "message": commit.summary
                })
                
            if not self.cancel_event.is_set():
                self.after(0, lambda: self._populate_table(commit_list))
        except Exception as e:
            if not self.cancel_event.is_set():
                self.after(0, lambda: self._show_error(str(e)))
                
    def _populate_table(self, commit_list):
        self.lbl_status.pack_forget()
        if not commit_list:
            self.lbl_status.config(text="No commits found for this file.")
            self.lbl_status.pack(padx=16, pady=4, fill="x")
            return
            
        for c in commit_list:
            self.tree.insert("", "end", values=(c["short_sha"], c["date"], c["author"], c["message"]), tags=(c["hexsha"],))
            
    def _show_error(self, err_msg):
        self.lbl_status.config(text=f"Error loading history: {err_msg}", foreground="#ef4444")
        
    def on_selection_change(self, event=None):
        selected = self.tree.selection()
        if selected:
            self.btn_diff.state(["!disabled"])
        else:
            self.btn_diff.state(["disabled"])
            
    def on_diff(self):
        selected = self.tree.selection()
        if not selected:
            return
        tags = self.tree.item(selected[0], "tags")
        if not tags:
            return
        hexsha = tags[0]
        
        self.btn_diff.state(["disabled"])
        # Keep Exit button enabled so the user can cancel/close the dialog while running
        self.lbl_status.config(text="Running Visual Diff in SolidWorks... Please wait.", foreground="#2563eb")
        
        # Spawn thread for diff
        diff_thread = threading.Thread(target=self._run_visual_diff, args=(hexsha,), daemon=True)
        diff_thread.start()
        
    def _run_visual_diff(self, hexsha):
        import pythoncom
        import win32com.client
        import shutil
        import subprocess
        import os
        import time

        # Initialize COM for this thread
        pythoncom.CoInitialize()

        try:
            # 1. Setup paths
            backup_dir = os.path.normpath(os.path.join(self.parent.workspace_path, ".backup"))
            os.makedirs(backup_dir, exist_ok=True)

            # Normalize path for git show (must be relative to repo and use forward slashes)
            git_file_path = self.file_rel_path
            if os.path.isabs(git_file_path):
                git_file_path = os.path.relpath(git_file_path, self.parent.workspace_path)
            git_file_path = git_file_path.replace("\\", "/")

            base, ext = os.path.splitext(os.path.basename(git_file_path))
            ext_lower = ext.lower()

            ours_temp_path = os.path.join(backup_dir, f"{base}_OURS{ext}")
            theirs_temp_path = os.path.join(backup_dir, f"{base}_THEIRS{ext}")

            # Remove previous temp files if they exist
            for temp_file in [ours_temp_path, theirs_temp_path]:
                if os.path.exists(temp_file):
                    try:
                        os.remove(temp_file)
                    except Exception:
                        pass

            # 2. Copy OURS (current version)
            src_ours = os.path.normpath(os.path.join(self.parent.workspace_path, self.file_rel_path))
            shutil.copy2(src_ours, ours_temp_path)

            # 3. Extract THEIRS (selected commit version)
            git_path = "git"
            if hasattr(self.parent.git_service, 'git_path') and self.parent.git_service.git_path:
                if os.path.exists(self.parent.git_service.git_path):
                    git_path = self.parent.git_service.git_path

            cmd = [git_path, "show", f"{hexsha}:{git_file_path}"]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.parent.workspace_path)
            if res.returncode != 0:
                raise RuntimeError(f"Git show failed: {res.stderr.decode('utf-8', errors='replace')}")

            data = res.stdout
            if data.startswith(b"version https://git-lfs"):
                # Smudge LFS
                smudge_cmd = [git_path, "lfs", "smudge"]
                res_smudge = subprocess.run(smudge_cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=self.parent.workspace_path)
                if res_smudge.returncode == 0:
                    data = res_smudge.stdout
                else:
                    print(f"Warning: git lfs smudge failed: {res_smudge.stderr.decode('utf-8')}")

            with open(theirs_temp_path, "wb") as f:
                f.write(data)

            if self.cancel_event.is_set():
                return

            # 4. Connect to SolidWorks (auto-launch if not running)
            print("Connecting to SolidWorks...", flush=True)
            sw_app = None

            # 4-A. Try to bind to an already-running instance
            try:
                raw_sw = win32com.client.GetActiveObject("SldWorks.Application")
                try:
                    import win32com.client.dynamic
                    sw_app = win32com.client.dynamic.Dispatch(raw_sw)
                except Exception:
                    sw_app = win32com.client.Dispatch(raw_sw)
                print("Bound to existing SolidWorks instance.", flush=True)
            except Exception:
                pass

            # 4-B. If not found, launch the configured SLDWORKS.exe and poll ROT up to 60 s
            if sw_app is None:
                try:
                    sldworks_exe = self.parent.load_solidworks_path()
                except Exception:
                    sldworks_exe = r"C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe"
                try:
                    sldworks_exe = os.path.abspath(os.path.expandvars(sldworks_exe))
                except Exception:
                    pass
                if os.path.exists(sldworks_exe):
                    print(f"SolidWorks not running - launching: {sldworks_exe}", flush=True)
                    self.after(0, lambda: self.lbl_status.config(
                        text="SolidWorks is launching... Please wait a moment.", foreground="#f59e0b"))
                    try:
                        import subprocess as _subprocess
                        _subprocess.Popen([sldworks_exe])
                        _poll_timeout = 60.0
                        _poll_start = time.time()
                        while time.time() - _poll_start < _poll_timeout:
                            if self.cancel_event.is_set():
                                return
                            try:
                                raw_sw = win32com.client.GetActiveObject("SldWorks.Application")
                                try:
                                    import win32com.client.dynamic
                                    sw_app = win32com.client.dynamic.Dispatch(raw_sw)
                                except Exception:
                                    sw_app = win32com.client.Dispatch(raw_sw)
                                print("SolidWorks launched and bound successfully.", flush=True)
                                break
                            except Exception:
                                time.sleep(0.5)
                    except Exception as _launch_err:
                        print(f"Failed to launch SolidWorks: {_launch_err}", flush=True)
                else:
                    print(
                        f"Configured SolidWorks executable not found: {sldworks_exe}. "
                        "Check 'solidworks_path' in config.json.",
                        flush=True,
                    )

            # 4-C. Fallback: GetObject
            if sw_app is None:
                try:
                    raw_sw = win32com.client.GetObject(Class="SldWorks.Application")
                    try:
                        import win32com.client.dynamic
                        sw_app = win32com.client.dynamic.Dispatch(raw_sw)
                    except Exception:
                        sw_app = win32com.client.Dispatch(raw_sw)
                    print("Bound via GetObject fallback.", flush=True)
                except Exception:
                    pass

            if sw_app is None:
                raise RuntimeError(
                    "Could not start or bind to SOLIDWORKS.\n"
                    "Please launch SOLIDWORKS manually and retry.\n"
                    "(Could not start or bind to SOLIDWORKS. Please launch it manually and retry.)"
                )

            sw_app.Visible = True

            # 5. Determine document type
            if ext_lower == ".sldprt":
                doc_type = 1  # swDocPART
            elif ext_lower == ".slddrw":
                doc_type = 3  # swDocDRAWING
            else:
                raise ValueError(f"Unsupported file extension for diff: {ext}")

            # 6. Open both files in SolidWorks
            # When opening .backup/ copies via the Diff button, block any files linked
            # via external references from being loaded together.
            #
            # [Mechanism]
            #  - swOpenDocOptions_Silent (1)                       : ignore popups/warnings
            #  - swOpenDocOptions_IgnoreActivationAndSuppression (64):
            #      suppresses automatic activation/loading of parent assemblies when
            #      opening parts/drawings.
            #      (Depending on the SolidWorks version, this is equivalent to
            #       swOpenDocOptions_DismissExternalReferences at the same value 0x40,
            #       used to suppress automatic parent loading.)
            #  - swOpenDocOptions_AutoMissingComponentResolve (128)  : missing component fallback
            #  - swOpenDocOptions_LoadModel (32) [for drawings]     : loads the model
            #      referenced by the drawing into memory. For Diff, this flag is omitted so
            #      only "cached views" are shown and the referenced sldprt is not loaded.
            #
            # [Key] Flags alone cannot block loading of external reference files.
            #  OpenDoc6 must be called while the user preference swLoadExternalReferences
            #  (number 242) is set to 0 (None) for SolidWorks to not load external
            #  reference files at all. (Same approach as sw_export_runner.py in this project.)
            #  After the call, the original preference value must be restored.
            #
            # swUserPreferences_e:
            #   242 = swLoadExternalReferences
            #     0 = swLoadExternalReferences_None  (do not load external references)
            #     1 = swLoadExternalReferences_All   (load all references)
            REF_PREF_SW_LOAD_EXT_REFS = 242
            REF_PREF_VAL_NONE = 0

            SW_OPT_SILENT = 1
            SW_OPT_IGNORE_ACTIVATION = 64   # DismissExternalReferences / IgnoreActivationAndSuppression
            SW_OPT_AUTO_MISSING = 128

            def open_document(file_path):
                print(f"Opening in SolidWorks (external references blocked): {file_path}", flush=True)
                error   = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
                warning = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)

                # Drawing (.slddrw): remove LoadModel(32) → do not load the referenced
                #   model; display only cached view data. Includes parent auto-load
                #   suppression (64).
                if doc_type == 3:    # swDocDRAWING
                    open_options = SW_OPT_SILENT | SW_OPT_IGNORE_ACTIVATION | SW_OPT_AUTO_MISSING
                elif doc_type == 1:  # swDocPART
                    open_options = SW_OPT_SILENT | SW_OPT_IGNORE_ACTIVATION | SW_OPT_AUTO_MISSING
                else:
                    open_options = SW_OPT_SILENT | SW_OPT_IGNORE_ACTIVATION | SW_OPT_AUTO_MISSING

                # Set user preference 242 to 0 (None) to block external reference loading
                orig_ext_ref_pref = None
                try:
                    orig_ext_ref_pref = sw_app.GetUserPreferenceIntegerValue(REF_PREF_SW_LOAD_EXT_REFS)
                    sw_app.SetUserPreferenceIntegerValue(REF_PREF_SW_LOAD_EXT_REFS, REF_PREF_VAL_NONE)
                except Exception as pe:
                    print(f"Warning: failed to set swLoadExternalReferences=None: {pe}", flush=True)

                model = None
                try:
                    model = sw_app.OpenDoc6(file_path, doc_type, open_options, "", error, warning)
                finally:
                    # Restore original preference value immediately after OpenDoc6 call
                    if orig_ext_ref_pref is not None:
                        try:
                            sw_app.SetUserPreferenceIntegerValue(REF_PREF_SW_LOAD_EXT_REFS, orig_ext_ref_pref)
                        except Exception:
                            pass

                if not model:
                    raise RuntimeError(
                        f"Failed to open document in SolidWorks: "
                        f"{os.path.basename(file_path)} (Error={error.value})"
                    )
                return model

            ours_path = os.path.normpath(ours_temp_path)
            theirs_path = os.path.normpath(theirs_temp_path)

            open_document(ours_path)
            open_document(theirs_path)

            # 7. Show info popup
            if not self.cancel_event.is_set():
                if ext_lower == ".sldprt":
                    msg = "Use Tools > Compare > Geometry menu to compare."
                else:  # .slddrw
                    msg = "Use Tools > Compare > Draw Compare menu to compare."
                self.after(0, lambda m=msg: self._on_diff_success_with_msg(m))

        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            print(f"Error in visual diff:\n{tb}", flush=True)
            if not self.cancel_event.is_set():
                self.after(0, lambda _e=str(e), _tb=tb: self._on_diff_error(f"{_e}\n\n{_tb}"))

        finally:
            pythoncom.CoUninitialize()

    def _on_diff_success_with_msg(self, msg):
        """Called when both files are opened in SolidWorks for manual comparison."""
        self.lbl_status.config(text="Visual Diff ready.", foreground="#10b981")
        self.btn_diff.state(["!disabled"])
        self.btn_exit.state(["!disabled"])
        messagebox.showinfo("Visual Diff", msg, parent=self)

    def _on_diff_error(self, err_msg):
        self.lbl_status.config(text="Visual Diff failed.", foreground="#ef4444")
        self.btn_diff.state(["!disabled"])
        self.btn_exit.state(["!disabled"])
        messagebox.showerror("Visual Diff Error", err_msg, parent=self)
        
    def on_exit(self):
        self.cancel_event.set()
        self.grab_release()
        
        # Clean up any temporary files registered for cleanup
        if hasattr(self, 'temp_files_to_clean'):
            for path in self.temp_files_to_clean:
                if path and os.path.exists(path):
                    try:
                        os.remove(path)
                    except Exception:
                        pass
                        
        self.destroy()


class DrawingDiffResultsDialog(tk.Toplevel):
    def __init__(self, parent, diff_images):
        super().__init__(parent)
        self.parent = parent
        self.diff_images = diff_images
        self.title("Drawing Diff Results")
        self.geometry("500x350")
        self.configure(bg="#f3f4f6")
        self.transient(parent)
        self.grab_set()
        
        # Header Label
        lbl_title = ttk.Label(self, text="Drawing Comparison Results", font=("TkDefaultFont", 12, "bold"), background="#f3f4f6")
        lbl_title.pack(anchor="w", padx=16, pady=(16, 4))
        
        lbl_desc = ttk.Label(self, text="Select a page to view the comparison image (Red highlights show differences):", font=("TkDefaultFont", 9), background="#f3f4f6", foreground="#4b5563")
        lbl_desc.pack(anchor="w", padx=16, pady=(0, 12))
        
        # Frame for Listbox and scrollbar
        list_frame = ttk.Frame(self)
        list_frame.pack(fill="both", expand=True, padx=16, pady=4)
        
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical")
        scrollbar.pack(side="right", fill="y")
        
        self.listbox = tk.Listbox(
            list_frame, 
            yscrollcommand=scrollbar.set, 
            font=("TkDefaultFont", 10),
            bg="#ffffff",
            fg="#1f2937",
            selectbackground="#059669",
            selectforeground="#ffffff",
            relief="flat",
            borderwidth=1
        )
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.listbox.yview)
        
        # Populate Listbox
        for img in self.diff_images:
            name = os.path.basename(img)
            self.listbox.insert("end", name)
            
        self.listbox.bind("<Double-Button-1>", self.on_view_selected)
        
        # Bottom Button Frame
        btn_frm = ttk.Frame(self)
        btn_frm.pack(fill="x", side="bottom", padx=16, pady=16)
        
        btn_view = ttk.Button(btn_frm, text="View Image", command=self.on_view_selected, style="Primary.TButton")
        btn_view.pack(side="right", padx=(8, 0))
        
        btn_close = ttk.Button(btn_frm, text="Close", command=self.destroy)
        btn_close.pack(side="right")
        
        # Center the window relative to parent
        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{x}+{y}")
        
    def on_view_selected(self, event=None):
        selected_indices = self.listbox.curselection()
        if not selected_indices:
            return
        idx = selected_indices[0]
        img_path = self.diff_images[idx]
        if os.path.exists(img_path):
            try:
                os.startfile(img_path)
            except Exception as e:
                messagebox.showerror("Error", f"Failed to open image view:\n{e}", parent=self)
        else:
            messagebox.showerror("Error", f"Image file not found:\n{img_path}", parent=self)


class CommitDescriptionDialog(tk.Toplevel):
    """Modal dialog for editing (File Manager) or viewing (History Log) multi-line
    commit bullet descriptions while keeping tables and check-in input single-line.
    """

    def __init__(
        self,
        parent,
        summary_text="",
        description_text="",
        readonly=False,
        title=None,
        meta_text="",
    ):
        super().__init__(parent)
        self.parent = parent
        self.readonly = readonly
        self.result = None  # Set to str when saved in edit mode; None when cancelled

        self.title(title or ("Commit Description (Read-Only)" if readonly else "Commit Description (Detailed Bullets)"))
        self.geometry("680x440")
        self.minsize(520, 320)
        self.configure(bg="#f3f4f6")
        self.transient(parent)
        self.grab_set()

        # Header frame: optional commit metadata + 1-line summary preview
        hdr = tk.Frame(self, bg="#f3f4f6")
        hdr.pack(fill="x", padx=16, pady=(12, 6))

        if meta_text:
            lbl_meta = ttk.Label(hdr, text=meta_text, foreground="#4b5563", background="#f3f4f6")
            lbl_meta.pack(anchor="w", pady=(0, 4))

        lbl_sum_title = ttk.Label(
            hdr,
            text="Summary (1-line):",
            font=("TkDefaultFont", 9, "bold"),
            foreground="#374151",
            background="#f3f4f6",
        )
        lbl_sum_title.pack(anchor="w")

        ent_sum = ttk.Entry(hdr)
        ent_sum.insert(0, summary_text or "(empty)")
        ent_sum.configure(state="readonly")
        ent_sum.pack(fill="x", pady=(2, 6))

        lbl_desc = ttk.Label(
            hdr,
            text="Detailed Changes (File-by-File Bullets):" if not readonly else "Detailed Description:",
            font=("TkDefaultFont", 9, "bold"),
            foreground="#374151",
            background="#f3f4f6",
        )
        lbl_desc.pack(anchor="w")

        # Multi-line text editor with vertical scrollbar
        body_frm = tk.Frame(self, bg="#f3f4f6")
        body_frm.pack(fill="both", expand=True, padx=16, pady=(0, 8))

        vsb = ttk.Scrollbar(body_frm, orient="vertical")
        vsb.pack(side="right", fill="y")

        self.txt_desc = tk.Text(
            body_frm,
            wrap="word",
            bg="#ffffff" if not readonly else "#f9fafb",
            fg="#1f2937",
            insertbackground="#000000",
            relief="solid",
            bd=1,
            highlightthickness=0,
            font="TkDefaultFont",
            yscrollcommand=vsb.set,
        )
        self.txt_desc.pack(side="left", fill="both", expand=True)
        vsb.config(command=self.txt_desc.yview)

        if description_text:
            self.txt_desc.insert("1.0", description_text)
        elif readonly:
            self.txt_desc.insert("1.0", "(No detailed description recorded for this commit.)")

        if readonly:
            self.txt_desc.configure(state="disabled")

        # Bottom action buttons
        btn_frm = tk.Frame(self, bg="#f3f4f6")
        btn_frm.pack(fill="x", padx=16, pady=(0, 12))

        if readonly:
            def _copy_all():
                full = summary_text or ""
                if description_text:
                    full = f"{full}\n\n{description_text}" if full else description_text
                try:
                    self.clipboard_clear()
                    self.clipboard_append(full)
                    self.update()
                except Exception:
                    pass

            btn_copy = ttk.Button(btn_frm, text="Copy All", command=_copy_all)
            btn_copy.pack(side="left")

            btn_close = ttk.Button(btn_frm, text="Close", style="Primary.TButton", command=self.destroy)
            btn_close.pack(side="right")
        else:
            def _clear():
                self.txt_desc.delete("1.0", tk.END)

            def _save():
                self.result = self.txt_desc.get("1.0", tk.END).strip()
                self.destroy()

            btn_clear = ttk.Button(btn_frm, text="Clear", command=_clear)
            btn_clear.pack(side="left")

            btn_save = ttk.Button(btn_frm, text="Save Description", style="Primary.TButton", command=_save)
            btn_save.pack(side="right", padx=(8, 0))

            btn_cancel = ttk.Button(btn_frm, text="Cancel", command=self.destroy)
            btn_cancel.pack(side="right")

        # Center relative to parent
        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{max(0, x)}+{max(0, y)}")

        self.bind("<Escape>", lambda _e: self.destroy())
        if not readonly:
            self.txt_desc.focus_set()


class LfsCleanupWizardDialog(tk.Toplevel):
    def __init__(self, parent, git_service):
        super().__init__(parent)
        self.parent = parent
        self.git_service = git_service
        self.title("Git LFS Cache Cleanup Wizard")
        self.geometry("520x440")
        self.resizable(False, False)
        self.configure(bg="#f3f4f6")
        self.transient(parent)
        self.grab_set()
        
        self.lfs_dir = os.path.normpath(os.path.join(self.git_service.repo_path, ".git", "lfs", "objects"))
        self.unused_files = []
        self.total_size_bytes = 0
        self.freed_size_bytes = 0
        self.kept_count = 0
        self.total_count = 0
        
        self.create_widgets()
        
        # Center the window
        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{x}+{y}")
        
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        
        # Auto-run analysis when opened
        self.start_analysis()

    def create_widgets(self):
        # Description
        lbl_desc = ttk.Label(self, text="Cleans up the `.git/lfs/objects/` folder by deleting unused binaries.\nKeeps only LFS files from the last 2 commits (depth = 2) and current index.", 
                             wraplength=480, justify="left", style="TLabel", font="TkDefaultFont")
        lbl_desc.pack(padx=16, pady=(16, 12), anchor="w")
        
        # Card Frame
        card = ttk.Frame(self, style="Card.TFrame")
        card.pack(padx=16, pady=4, fill="both", expand=True)
        
        # Grid layout for stats inside the card
        stats_frm = tk.Frame(card, bg="#ffffff")
        stats_frm.pack(padx=16, pady=16, fill="both", expand=True)
        stats_frm.columnconfigure(0, weight=0)
        stats_frm.columnconfigure(1, weight=1)
        
        labels = [
            ("LFS Cache Path:", 0),
            ("Total Files in Cache:", 1),
            ("Total Cache Size:", 2),
            ("Kept Files (last 2 commits + index):", 3),
            ("Files to Delete:", 4),
            ("Estimated Space to Free:", 5)
        ]
        
        self.val_labels = {}
        for text, row in labels:
            lbl_name = tk.Label(stats_frm, text=text, bg="#ffffff", fg="#374151", font="TkDefaultFont", anchor="w")
            lbl_name.grid(row=row, column=0, sticky="w", pady=3)
            
            lbl_val = tk.Label(stats_frm, text="-", bg="#ffffff", fg="#1f2937", font="TkDefaultFont", anchor="w")
            lbl_val.grid(row=row, column=1, sticky="w", padx=10, pady=3)
            self.val_labels[text] = lbl_val
            
        self.val_labels["LFS Cache Path:"].config(text=self.lfs_dir, wraplength=320, justify="left")
        
        # Progress & Status Frame
        self.progress_frm = tk.Frame(self, bg="#f3f4f6")
        self.progress_frm.pack(padx=16, pady=8, fill="x")
        
        self.lbl_status = ttk.Label(self.progress_frm, text="Initializing...", style="TLabel", font="TkDefaultFont")
        self.lbl_status.pack(anchor="w")
        
        self.progress = ttk.Progressbar(self.progress_frm, mode="determinate", style="Custom.Horizontal.TProgressbar")
        self.progress.pack(fill="x", pady=(4, 0))
        
        # Buttons Frame
        btn_frm = ttk.Frame(self, style="TFrame")
        btn_frm.pack(padx=16, pady=16, fill="x", side="bottom")
        
        self.btn_close = ttk.Button(btn_frm, text="Close", command=self.on_close)
        self.btn_close.pack(side="right", padx=(8, 0))
        
        self.btn_cleanup = ttk.Button(btn_frm, text="Cleanup Cache", style="Primary.TButton", command=self.start_cleanup, state="disabled")
        self.btn_cleanup.pack(side="right", padx=(8, 0))
        
        self.btn_analyze = ttk.Button(btn_frm, text="Re-Analyze", command=self.start_analysis, state="disabled")
        self.btn_analyze.pack(side="right")

    def start_analysis(self):
        self.btn_analyze.config(state="disabled")
        self.btn_cleanup.config(state="disabled")
        self.lbl_status.config(text="Analyzing LFS cache and commit history...")
        self.progress.config(mode="indeterminate")
        self.progress.start(10)
        
        threading.Thread(target=self.run_analysis, daemon=True).start()

    def run_analysis(self):
        try:
            if not os.path.exists(self.lfs_dir):
                def on_no_lfs():
                    self.progress.stop()
                    self.progress.config(mode="determinate", value=0)
                    self.lbl_status.config(text="No LFS cache directory found.")
                    self.btn_analyze.config(state="normal")
                    for k in self.val_labels:
                        if k != "LFS Cache Path:":
                            self.val_labels[k].config(text="0")
                self.parent.task_queue.put(('sw_status', None, on_no_lfs))
                return
                
            kept_oids = set()
            
            def collect_oids(ref=None):
                cmd = ["git", "lfs", "ls-files", "-l"]
                if ref:
                    cmd.append(ref)
                try:
                    out = self.git_service._run_lfs_cmd(cmd, check=False)
                    if out:
                        for line in out.splitlines():
                            line = line.strip()
                            if line:
                                parts = line.split(maxsplit=2)
                                if parts:
                                    oid = parts[0]
                                    if len(oid) == 64:
                                        kept_oids.add(oid)
                except Exception as e:
                    print(f"Error listing LFS files for {ref or 'index'}: {e}")
                    
            collect_oids() # Current index / working tree
            
            has_head = False
            try:
                self.git_service._run_lfs_cmd(["git", "rev-parse", "--verify", "HEAD"], check=True)
                has_head = True
            except Exception:
                pass
                
            if has_head:
                collect_oids("HEAD")
                has_parent = False
                try:
                    self.git_service._run_lfs_cmd(["git", "rev-parse", "--verify", "HEAD~1"], check=True)
                    has_parent = True
                except Exception:
                    pass
                if has_parent:
                    collect_oids("HEAD~1")
            
            all_lfs_files = []
            for root, dirs, files in os.walk(self.lfs_dir):
                for f in files:
                    if len(f) == 64:
                        path = os.path.join(root, f)
                        try:
                            size = os.path.getsize(path)
                            all_lfs_files.append((path, f, size))
                        except Exception:
                            pass
            
            self.unused_files = []
            self.total_size_bytes = 0
            unused_size_bytes = 0
            self.kept_count = 0
            self.total_count = len(all_lfs_files)
            
            for path, oid, size in all_lfs_files:
                self.total_size_bytes += size
                if oid in kept_oids:
                    self.kept_count += 1
                else:
                    self.unused_files.append((path, size))
                    unused_size_bytes += size
            
            def format_size(size_in_bytes):
                if size_in_bytes < 1024:
                    return f"{size_in_bytes} B"
                elif size_in_bytes < 1024 * 1024:
                    return f"{size_in_bytes / 1024:.2f} KB"
                elif size_in_bytes < 1024 * 1024 * 1024:
                    return f"{size_in_bytes / (1024 * 1024):.2f} MB"
                else:
                    return f"{size_in_bytes / (1024 * 1024 * 1024):.2f} GB"
            
            def on_done():
                self.progress.stop()
                self.progress.config(mode="determinate", value=0)
                self.lbl_status.config(text="Analysis complete. Ready to clean up.")
                
                self.val_labels["Total Files in Cache:"].config(text=f"{self.total_count}")
                self.val_labels["Total Cache Size:"].config(text=format_size(self.total_size_bytes))
                self.val_labels["Kept Files (last 2 commits + index):"].config(text=f"{self.kept_count}")
                self.val_labels["Files to Delete:"].config(text=f"{len(self.unused_files)}")
                self.val_labels["Estimated Space to Free:"].config(text=format_size(unused_size_bytes))
                
                self.btn_analyze.config(state="normal")
                if self.unused_files:
                    self.btn_cleanup.config(state="normal")
                else:
                    self.btn_cleanup.config(state="disabled")
                    self.lbl_status.config(text="Cache is already clean! No unused files to delete.")
                    
            self.parent.task_queue.put(('sw_status', None, on_done))
            
        except Exception as err:
            def on_fail(e_msg=str(err)):
                self.progress.stop()
                self.progress.config(mode="determinate", value=0)
                self.lbl_status.config(text=f"Analysis failed: {e_msg}")
                self.btn_analyze.config(state="normal")
            self.parent.task_queue.put(('sw_status', None, on_fail))

    def start_cleanup(self):
        if not self.unused_files:
            return
        
        confirm = messagebox.askyesno(
            "Confirm Cleanup",
            f"Are you sure you want to delete {len(self.unused_files)} unused LFS cache files?\n"
            f"This will free up local disk space. Deleted files can be re-downloaded if needed."
        )
        if not confirm:
            return
            
        self.btn_analyze.config(state="disabled")
        self.btn_cleanup.config(state="disabled")
        self.btn_close.config(state="disabled")
        self.lbl_status.config(text="Deleting unused LFS cache files...")
        self.progress.config(mode="determinate", value=0)
        
        threading.Thread(target=self.run_cleanup, daemon=True).start()

    def run_cleanup(self):
        deleted_count = 0
        self.freed_size_bytes = 0
        total_to_delete = len(self.unused_files)
        
        try:
            for idx, (path, size) in enumerate(self.unused_files):
                try:
                    if os.path.exists(path):
                        os.remove(path)
                        deleted_count += 1
                        self.freed_size_bytes += size
                except Exception as e:
                    print(f"Failed to delete {path}: {e}")
                
                if (idx + 1) % 10 == 0 or (idx + 1) == total_to_delete:
                    val = int(((idx + 1) / total_to_delete) * 100)
                    def update_progress(v=val, count=deleted_count):
                        self.progress.config(value=v)
                        self.lbl_status.config(text=f"Deleted {count}/{total_to_delete} files...")
                    self.parent.task_queue.put(('sw_status', None, update_progress))
            
            # Post-cleanup: clean up any empty folders under lfs_dir
            cleaned_dirs = 0
            for root, dirs, files in os.walk(self.lfs_dir, topdown=False):
                for d in dirs:
                    dir_path = os.path.join(root, d)
                    try:
                        if not os.listdir(dir_path):
                            os.rmdir(dir_path)
                            cleaned_dirs += 1
                    except Exception as e:
                        print(f"Failed to remove empty directory {dir_path}: {e}")
            
            def format_size(size_in_bytes):
                if size_in_bytes < 1024:
                    return f"{size_in_bytes} B"
                elif size_in_bytes < 1024 * 1024:
                    return f"{size_in_bytes / 1024:.2f} KB"
                elif size_in_bytes < 1024 * 1024 * 1024:
                    return f"{size_in_bytes / (1024 * 1024):.2f} MB"
                else:
                    return f"{size_in_bytes / (1024 * 1024 * 1024):.2f} GB"
            
            freed_str = format_size(self.freed_size_bytes)
            log_msg = f"🧹 LFS CACHE CLEANUP: Deleted {deleted_count} unused files. Freed {freed_str}."
            
            def on_done():
                self.progress.config(value=100)
                self.lbl_status.config(text=f"Cleanup complete! Freed {freed_str}.")
                messagebox.showinfo("Cleanup Complete", f"Successfully deleted {deleted_count} files.\nFreed {freed_str} of disk space.")
                
                self.parent.write_log(log_msg, "success")
                
                self.btn_analyze.config(state="normal")
                self.btn_cleanup.config(state="disabled")
                self.btn_close.config(state="normal")
                
                self.unused_files = []
                self.val_labels["Total Files in Cache:"].config(text=f"{self.kept_count}")
                self.val_labels["Total Cache Size:"].config(text=format_size(max(0, self.total_size_bytes - self.freed_size_bytes)))
                self.val_labels["Files to Delete:"].config(text="0")
                self.val_labels["Estimated Space to Free:"].config(text="0 B")
                
            self.parent.task_queue.put(('sw_status', None, on_done))
            
        except Exception as err:
            def on_fail(e_msg=str(err)):
                self.lbl_status.config(text=f"Cleanup failed: {e_msg}")
                self.btn_analyze.config(state="normal")
                self.btn_close.config(state="normal")
            self.parent.task_queue.put(('sw_status', None, on_fail))

    def on_close(self):
        if self.btn_close.cget("state") == "disabled":
            return
        self.grab_release()
        self.destroy()


class OrphanFilesDialog(tk.Toplevel):
    """Lists .sldprt files that no assembly in the current file-list scope references.

    Orphan drawings (drawings that only reference orphan parts) are listed as well so
    the user can remove them together. Deleting removes the files from disk and stages
    the deletion with ``git rm``; the commit itself is performed by the normal Upload
    flow.
    """

    STATUS_DISPLAY = {
        'modified': '🟢 Modified',
        'untracked': '🔵 New File',
        'deleted': '🔴 Deleted',
        'unmodified': '⚪ Unmodified',
    }

    def __init__(self, parent, git_service, workspace_path, parts, assemblies,
                 drawings, scope_label):
        super().__init__(parent)
        self.parent = parent
        self.git_service = git_service
        self.workspace_path = workspace_path
        self.scope_label = scope_label or "All Files"
        self.candidate_parts = list(parts or [])
        self.scope_assemblies = list(assemblies or [])
        self.scope_drawings = list(drawings or [])

        self.rows = {}          # tree item id -> {'rel': str, 'kind': 'part'|'drawing'}
        self.rel_items = {}     # normalized rel path -> tree item id
        self.part_drawings = {} # orphan part rel -> [drawing rel]
        self.scan_proc = None
        self.is_scanning = False
        self.is_deleting = False
        self._closed = False

        # Snapshot the git status / lock state of the file table for warnings.
        self.status_map = {}
        self.lock_map = {}
        for entry in (getattr(parent, 'files_data', None) or []):
            key = self._key(entry.get('file', ''))
            if not key:
                continue
            self.status_map[key] = entry.get('status', 'unmodified')
            self.lock_map[key] = {
                'locked': entry.get('locked', False),
                'locked_by': entry.get('locked_by'),
                'is_our_lock': entry.get('is_our_lock', False),
            }

        self.title("Orphan Files")
        self.geometry("860x560")
        self.minsize(720, 420)
        self.configure(bg="#f3f4f6")
        self.transient(parent)
        self.grab_set()

        self.create_widgets()

        # Center over the main window
        self.update_idletasks()
        try:
            x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
            y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
            self.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.start_scan()

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _key(rel_path):
        return str(rel_path or "").replace("\\", "/").lower()

    @staticmethod
    def _format_size(size_bytes):
        size = float(size_bytes)
        if size < 1024:
            return f"{int(size)} B"
        if size < 1024 * 1024:
            return f"{size / 1024:.1f} KB"
        if size < 1024 * 1024 * 1024:
            return f"{size / (1024 * 1024):.1f} MB"
        return f"{size / (1024 * 1024 * 1024):.2f} GB"

    def _ui(self, fn):
        """Run fn on the GUI thread (callbacks may arrive after the dialog closes)."""
        if self._closed:
            return

        def wrapped():
            if self._closed:
                return
            try:
                if not self.winfo_exists():
                    return
            except Exception:
                return
            try:
                fn()
            except tk.TclError:
                pass

        try:
            self.parent.task_queue.put(('callback', None, wrapped))
        except Exception:
            pass

    # ---------------------------------------------------------------- widgets
    def create_widgets(self):
        header = ttk.Frame(self)
        header.pack(fill="x", padx=16, pady=(14, 2))

        ttk.Label(
            header,
            text=("Orphan files are .sldprt files that no assembly in the current scope "
                  "references. Drawings that only reference orphan parts are listed as well."),
            wraplength=800, justify="left", style="TLabel",
        ).pack(anchor="w")

        scope_color = "#b45309" if self.scope_label != "All Files" else "#374151"
        tk.Label(
            header,
            text=(f"Scope: {self.scope_label}   |   Candidates: {len(self.candidate_parts)} part(s), "
                  f"{len(self.scope_assemblies)} assembly(ies), {len(self.scope_drawings)} drawing(s)"),
            bg="#f3f4f6", fg=scope_color, font="TkDefaultFont", anchor="w", justify="left",
        ).pack(anchor="w", pady=(6, 0))

        if self.scope_label != "All Files":
            tk.Label(
                header,
                text="⚠ References from files outside this filter were NOT checked.",
                bg="#f3f4f6", fg="#b45309", font=("TkDefaultFont", 8, "bold"), anchor="w",
            ).pack(anchor="w")
        if not self.scope_assemblies:
            tk.Label(
                header,
                text="⚠ No assemblies in scope: every listed part will be considered orphan.",
                bg="#f3f4f6", fg="#b45309", font=("TkDefaultFont", 8, "bold"), anchor="w",
            ).pack(anchor="w")

        progress_frm = ttk.Frame(self)
        progress_frm.pack(fill="x", padx=16, pady=(6, 4))
        self.lbl_status = ttk.Label(progress_frm, text="Preparing scan...", style="TLabel")
        self.lbl_status.pack(anchor="w")
        self.progress = ttk.Progressbar(progress_frm, mode="indeterminate")
        self.progress.pack(fill="x", pady=(4, 0))

        table_frm = ttk.Frame(self)
        table_frm.pack(fill="both", expand=True, padx=16, pady=4)

        self.tree = ttk.Treeview(
            table_frm,
            columns=("path", "size", "status", "kind"),
            show="headings",
            selectmode="extended",
        )
        self.tree.heading("path", text="File Path", anchor="w")
        self.tree.heading("size", text="Size", anchor="e")
        self.tree.heading("status", text="Git Status", anchor="center")
        self.tree.heading("kind", text="Type", anchor="center")
        self.tree.column("path", anchor="w", width=470, stretch=True)
        self.tree.column("size", anchor="e", width=90, stretch=False)
        self.tree.column("status", anchor="center", width=110, stretch=False)
        self.tree.column("kind", anchor="center", width=170, stretch=False)
        vsb = ttk.Scrollbar(table_frm, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        self.tree.tag_configure("part", foreground="#059669")
        self.tree.tag_configure("drawing", foreground="#b45309")

        self.tree.bind("<<TreeviewSelect>>", self._update_selected_label)
        self.tree.bind("<Control-a>", self.select_all)
        self.tree.bind("<Control-A>", self.select_all)

        footer = ttk.Frame(self)
        footer.pack(fill="x", padx=16, pady=(4, 14))

        self.lbl_selected = ttk.Label(footer, text="Selected: 0", style="TLabel")
        self.lbl_selected.pack(side="left")

        self.btn_close = ttk.Button(footer, text="Close", command=self.on_close)
        self.btn_close.pack(side="right", padx=(8, 0))

        self.btn_delete = ttk.Button(
            footer, text="Delete Selected", style="Danger.TButton",
            command=self.on_delete_selected, state="disabled",
        )
        self.btn_delete.pack(side="right", padx=(8, 0))

        self.btn_select_all = ttk.Button(
            footer, text="Select All", command=self.select_all, state="disabled",
        )
        self.btn_select_all.pack(side="right", padx=(8, 0))

        self.btn_rescan = ttk.Button(footer, text="Re-scan", command=self.start_scan)
        self.btn_rescan.pack(side="right")

    # ---------------------------------------------------------------- scanning
    def start_scan(self):
        if self.is_scanning or self.is_deleting:
            return
        self.is_scanning = True
        self._clear_rows()
        self.btn_delete.config(state="disabled")
        self.btn_select_all.config(state="disabled")
        self.btn_rescan.config(state="disabled")
        self.lbl_status.config(text="Starting SolidWorks dependency scan...")
        self.progress.config(mode="indeterminate")
        self.progress.start(12)
        self.parent.write_log(
            f"Orphan scan started (scope: '{self.scope_label}', "
            f"{len(self.scope_assemblies)} assembly(ies)).", "info"
        )
        threading.Thread(target=self.run_scan, daemon=True).start()

    def run_scan(self):
        """Worker thread: run sw_top_finder.py in orphan mode and parse its JSON result."""
        import tempfile

        tmp_paths = []
        proc = None
        try:
            def write_list(items, prefix):
                fd, path = tempfile.mkstemp(prefix=f"git4sw_{prefix}_", suffix=".json")
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(list(items or []), fh)
                tmp_paths.append(path)
                return path

            assemblies_file = write_list(self.scope_assemblies, "asm")
            parts_file = write_list(self.candidate_parts, "part")
            drawings_file = write_list(self.scope_drawings, "drw")

            script_dir = os.path.dirname(os.path.abspath(__file__))
            runner_path = os.path.join(script_dir, "sw_top_finder.py")
            sldworks_exe = self.parent.load_solidworks_path()
            try:
                sldworks_exe = os.path.abspath(os.path.expandvars(sldworks_exe))
            except Exception:
                pass

            env_vars = os.environ.copy()
            env_vars["PYTHONIOENCODING"] = "utf-8"
            env_vars["GIT4SW_SOLIDWORKS_PATH"] = sldworks_exe

            cmd = [
                sys.executable, "-u", runner_path, self.workspace_path,
                "--mode", "orphans",
                "--assemblies-file", assemblies_file,
                "--parts-file", parts_file,
                "--drawings-file", drawings_file,
                "--solidworks-path", sldworks_exe,
            ]
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="replace",
                env=env_vars,
            )
            self.scan_proc = proc

            json_result = None
            for line in proc.stdout:
                clean = line.strip()
                if not clean:
                    continue
                if clean.startswith("{"):
                    try:
                        json_result = json.loads(clean)
                    except Exception:
                        pass
                elif clean.startswith("[PROGRESS]"):
                    tokens = clean.split()
                    if len(tokens) >= 3 and "/" in tokens[2]:
                        phase = tokens[1]
                        done, total = tokens[2].split("/", 1)
                        if phase == "A":
                            self._ui(lambda d=done, t=total: self._update_progress(
                                f"Scanning assemblies... {d}/{t}", d, t))
                        elif phase == "D":
                            self._ui(lambda d=done, t=total: self._update_progress(
                                f"Checking drawings... {d}/{t}", d, t))
                elif clean.lower().startswith("error"):
                    self.parent.write_log(clean, "warning")

            returncode = proc.wait()
            self.scan_proc = None

            if self._closed:
                return
            if json_result and json_result.get("error"):
                self._ui(lambda: self.on_scan_failed(str(json_result["error"])))
            elif json_result is not None:
                self._ui(lambda: self.on_scan_done(json_result))
            else:
                self._ui(lambda: self.on_scan_failed(
                    f"Scanner produced no result (exit code {returncode})."))
        except Exception as e:
            if not self._closed:
                self._ui(lambda: self.on_scan_failed(str(e)))
        finally:
            self.scan_proc = None
            for path in tmp_paths:
                try:
                    os.remove(path)
                except Exception:
                    pass

    def _update_progress(self, text, done, total):
        try:
            total_int = max(int(total), 1)
            done_int = max(min(int(done), total_int), 0)
            self.progress.stop()
            self.progress.config(mode="determinate", maximum=total_int, value=done_int)
            self.lbl_status.config(text=text)
        except Exception:
            pass

    def on_scan_done(self, result):
        self.is_scanning = False
        self.progress.stop()
        self.progress.config(mode="determinate", value=0)
        self.btn_rescan.config(state="normal")

        orphans = list(result.get("orphans") or [])
        self.part_drawings = {
            str(part).replace("\\", "/"): [str(d).replace("\\", "/") for d in drawings]
            for part, drawings in (result.get("orphan_part_drawings") or {}).items()
        }
        drawing_set = sorted({d for draws in self.part_drawings.values() for d in draws})

        for rel in sorted(orphans):
            self._add_row(rel, "part")
        for rel in drawing_set:
            self._add_row(rel, "drawing")

        if not orphans and not drawing_set:
            self.lbl_status.config(text="No orphan files found in the current list.")
            self.btn_delete.config(state="disabled")
            self.btn_select_all.config(state="disabled")
            self.parent.write_log("Orphan scan complete: no orphan files found.", "info")
            return

        self.lbl_status.config(
            text=(f"Scan complete: {len(orphans)} orphan part(s), "
                  f"{len(drawing_set)} related drawing(s) found.")
        )
        self.btn_select_all.config(state="normal")
        self._update_selected_label()
        self.parent.write_log(
            f"Orphan scan complete: {len(orphans)} orphan part(s), "
            f"{len(drawing_set)} related drawing(s).", "info"
        )

    def on_scan_failed(self, message):
        self.is_scanning = False
        self.progress.stop()
        self.progress.config(mode="determinate", value=0)
        self.btn_rescan.config(state="normal")
        self.lbl_status.config(text=f"Scan failed: {message}")
        self.parent.write_log(f"Orphan scan failed: {message}", "error")

    # ---------------------------------------------------------------- table rows
    def _clear_rows(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.rows.clear()
        self.rel_items.clear()
        self._update_selected_label()

    def _add_row(self, rel_path, kind):
        rel_path = rel_path.replace("\\", "/")
        abs_path = os.path.join(self.workspace_path, rel_path)
        try:
            size_txt = self._format_size(os.path.getsize(abs_path))
        except Exception:
            size_txt = "-"
        status = self.status_map.get(self._key(rel_path), "unmodified")
        status_txt = self.STATUS_DISPLAY.get(status, status)
        kind_txt = "Part" if kind == "part" else "Drawing (orphan part)"
        item = self.tree.insert(
            "", "end",
            values=(rel_path.replace("/", "\\"), size_txt, status_txt, kind_txt),
            tags=(kind,),
        )
        self.rows[item] = {"rel": rel_path, "kind": kind}
        self.rel_items[self._key(rel_path)] = item

    def select_all(self, event=None):
        if self.tree.get_children():
            self.tree.selection_set(self.tree.get_children())
        self._update_selected_label()
        return "break"

    def _update_selected_label(self, event=None):
        if self.is_scanning or self.is_deleting:
            return
        count = len(self.tree.selection())
        self.lbl_selected.config(text=f"Selected: {count}")
        self.btn_delete.config(state="normal" if count else "disabled")

    # ---------------------------------------------------------------- deletion
    def on_delete_selected(self):
        if self.is_deleting or self.is_scanning:
            return

        selected_items = self.tree.selection()
        if not selected_items:
            self.lbl_status.config(text="Select at least one file to delete.")
            return

        targets = []
        part_targets = []
        for item in selected_items:
            row = self.rows.get(item)
            if not row:
                continue
            targets.append(row["rel"])
            if row["kind"] == "part":
                part_targets.append(row["rel"])

        # Offer to include the orphan drawings of the selected parts.
        related = []
        for rel in part_targets:
            for drawing in self.part_drawings.get(rel, []):
                if drawing not in targets and drawing not in related:
                    related.append(drawing)
        if related:
            preview = "\n".join(f"  - {rel}" for rel in related[:10])
            if len(related) > 10:
                preview += f"\n  ... and {len(related) - 10} more"
            include = messagebox.askyesno(
                "Include Drawings",
                f"{len(related)} orphan drawing(s) reference the selected part(s):\n\n"
                f"{preview}\n\nDelete them together with the selected part(s)?",
                parent=self,
            )
            if include:
                targets.extend(related)

        # Block deletion of files that are open in SolidWorks or locked by others.
        open_lower = {str(f).lower() for f in getattr(self.parent, "last_open_files", set())}
        open_targets = [rel for rel in targets if rel.lower() in open_lower]
        locked_targets = []
        for rel in targets:
            info = self.lock_map.get(self._key(rel))
            if info and info.get("locked") and not info.get("is_our_lock"):
                locked_targets.append(rel)
        if open_targets or locked_targets:
            blocks = []
            if open_targets:
                text = "Open in SolidWorks (close them first):\n" + "\n".join(
                    f"  - {p}" for p in open_targets[:10])
                if len(open_targets) > 10:
                    text += f"\n  ... and {len(open_targets) - 10} more"
                blocks.append(text)
            if locked_targets:
                text = "Locked by another user (unlock first):\n" + "\n".join(
                    f"  - {p}" for p in locked_targets[:10])
                if len(locked_targets) > 10:
                    text += f"\n  ... and {len(locked_targets) - 10} more"
                blocks.append(text)
            messagebox.showwarning(
                "Cannot Delete Orphan Files", "\n\n".join(blocks), parent=self)
            self.lbl_status.config(text="Some selected files cannot be deleted. See the warning.")
            return

        modified = [rel for rel in targets if self.status_map.get(self._key(rel)) == "modified"]
        drawing_count = sum(1 for rel in targets if rel.lower().endswith(".slddrw"))

        preview = "\n".join(f"  - {rel}" for rel in targets[:15])
        if len(targets) > 15:
            preview += f"\n  ... and {len(targets) - 15} more"

        warnings = []
        if modified:
            warnings.append(
                f"⚠ WARNING: {len(modified)} selected file(s) have uncommitted changes. "
                f"Their edits will be lost permanently.")
        if drawing_count:
            warnings.append(
                f"⚠ WARNING: {drawing_count} drawing(s) of orphan parts are included in this deletion.")
        if self.scope_label != "All Files":
            warnings.append(
                f"⚠ WARNING: Scan scope was '{self.scope_label}' only. References from files "
                f"outside this filter were not checked.")
        warnings.append(
            "The files are deleted from disk and the deletion is staged with 'git rm'. "
            "Use Upload to commit the deletion.")

        message = (
            f"Delete {len(targets)} file(s)?\n\n{preview}\n\n" + "\n\n".join(warnings)
        )
        if not messagebox.askyesno("Delete Orphan Files", message, icon="warning", parent=self):
            return

        self.is_deleting = True
        self.btn_delete.config(state="disabled")
        self.btn_select_all.config(state="disabled")
        self.btn_rescan.config(state="disabled")
        self.btn_close.config(state="disabled")
        self.lbl_status.config(text=f"Deleting {len(targets)} file(s)...")
        self.progress.config(mode="indeterminate")
        self.progress.start(12)
        threading.Thread(
            target=self.run_delete, args=(targets, bool(modified)), daemon=True
        ).start()

    def run_delete(self, targets, force):
        """Worker thread: release our LFS locks, then delete and stage the files."""
        failed_unlock = []
        try:
            our_locks = [
                rel for rel in targets
                if self.lock_map.get(self._key(rel), {}).get("is_our_lock")
            ]
            if our_locks:
                try:
                    for rel_path, ok, result in self.git_service.batch_unlock_files(our_locks):
                        if not ok:
                            failed_unlock.append(f"{rel_path}: {result}")
                except Exception as e:
                    failed_unlock.append(str(e))
            deleted, failed = self.git_service.delete_workspace_files(targets, force=force)
        except Exception as e:
            deleted, failed = [], [(rel, str(e)) for rel in targets]

        self._ui(lambda: self.on_delete_done(deleted, failed, failed_unlock))

    def on_delete_done(self, deleted, failed, failed_unlock):
        self.is_deleting = False
        self.progress.stop()
        self.progress.config(mode="determinate", value=0)
        self.btn_rescan.config(state="normal")
        self.btn_close.config(state="normal")

        for rel in deleted:
            item = self.rel_items.get(self._key(rel))
            if item is not None:
                try:
                    self.tree.delete(item)
                except Exception:
                    pass
                self.rows.pop(item, None)
                self.rel_items.pop(self._key(rel), None)

        self._update_selected_label()
        if deleted:
            self.lbl_status.config(
                text=f"Deleted {len(deleted)} file(s). Use Upload to commit the deletion.")
            self.parent.write_log(
                f"Orphan cleanup: deleted {len(deleted)} file(s) and staged the deletion. "
                f"Use Upload to commit.", "success")
        if failed_unlock:
            self.parent.write_log(
                f"Orphan cleanup: {len(failed_unlock)} LFS lock(s) could not be released "
                f"(deletion continued).", "warning")

        if failed:
            detail = "\n".join(f"  - {rel}: {reason}" for rel, reason in failed[:12])
            if len(failed) > 12:
                detail += f"\n  ... and {len(failed) - 12} more"
            self.lbl_status.config(text=f"{len(failed)} file(s) could not be deleted.")
            messagebox.showwarning(
                "Some Files Were Not Deleted",
                f"{len(failed)} file(s) could not be deleted:\n\n{detail}",
                parent=self,
            )
            self.parent.write_log(
                f"Orphan cleanup failed for {len(failed)} file(s).", "error")

        if not self.rows:
            self.btn_select_all.config(state="disabled")
            self.btn_delete.config(state="disabled")

        # Keep the File Manager table and its "Deleted" staging status in sync.
        try:
            self.parent.refresh_file_list()
        except Exception:
            pass

    # ---------------------------------------------------------------- closing
    def on_close(self):
        if self.is_deleting:
            messagebox.showinfo(
                "Please Wait", "A deletion is in progress. Please wait for it to finish.",
                parent=self)
            return
        self._closed = True
        proc = self.scan_proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            self.grab_release()
        except Exception:
            pass
        try:
            if getattr(self.parent, "_orphan_dialog", None) is self:
                self.parent._orphan_dialog = None
        except Exception:
            pass
        self.destroy()


def queue_during_bg_tasks(method):
    import functools
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        def task():
            method(self, *args, **kwargs)
        task._action_name = method.__name__
        if self.bg_tasks_count > 0:
            action_name = method.__name__.replace("_", " ").title()
            if method.__name__ in ("refresh_file_list", "refresh_history"):
                if any(getattr(t, "_action_name", None) == method.__name__ for t in self.pending_button_tasks):
                    return
            if "Refresh" not in action_name:
                self.write_log(f"Working state: '{action_name}' queued and will start after the active process finishes.", "info")
            self.pending_button_tasks.append(task)
        else:
            task()
    return wrapper


class ExitUploadDialog(tk.Toplevel):
    """Dialog shown when closing the app with unsaved Modified files."""
    def __init__(self, parent, modified_count):
        super().__init__(parent)
        self.title("Upload Changes")
        self.geometry("440x190")
        self.resizable(False, False)
        self.configure(bg="#f3f4f6")
        self.transient(parent)
        self.grab_set()

        self.result = None  # "upload" or "dont_upload"

        lbl = ttk.Label(
            self,
            text=f"There are {modified_count} modified file(s) in the repository.\n\n"
                 "Would you like to upload them before exiting?",
            wraplength=400, justify="left", style="TLabel"
        )
        lbl.pack(padx=16, pady=16, fill="x")

        btn_frm = ttk.Frame(self, style="TFrame")
        btn_frm.pack(padx=16, pady=16, fill="x")

        btn_upload = ttk.Button(btn_frm, text="Upload", style="Primary.TButton", command=self.on_upload)
        btn_upload.pack(side="right", padx=(8, 0))

        btn_dont = ttk.Button(btn_frm, text="Don't Upload", command=self.on_dont_upload)
        btn_dont.pack(side="right")

        # Center relative to parent
        self.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{x}+{y}")

        self.protocol("WM_DELETE_WINDOW", self.on_dont_upload)

    def on_upload(self):
        self.result = "upload"
        self.destroy()

    def on_dont_upload(self):
        self.result = "dont_upload"
        self.destroy()


class GIT4SWApp(tk.Tk):
    def __init__(self, workspace_path, config_path="config.json"):
        super().__init__()
        self.workspace_path = workspace_path
        self.config_path = os.path.abspath(config_path)
        self.pending_button_tasks = []
        self.current_view_index = 0
        self.check_and_load_config()
        
        # Initialize Services
        self.git_service = GitService(self.workspace_path, self.config_path)
        self.sw_service = SolidWorksMonitorService()
        
        # Queue for thread communication
        self.task_queue = queue.Queue()
        
        # State tracking for branch switching
        self.is_switching_branch = False
        self.bg_tasks_count = 0
        self.last_active_branch = ""
        
        self.title("GIT4SW")
        self.geometry("1100x600")
        
        # Set window icon
        script_dir = os.path.dirname(os.path.abspath(__file__))
        icon_path = os.path.join(script_dir, "GIT4SW.ico")
        if os.path.exists(icon_path):
            try:
                self.iconbitmap(default=icon_path)
            except Exception:
                try:
                    self.iconbitmap(icon_path)
                except Exception as e:
                    print(f"Failed to load icon: {e}")
                    
        self.configure(bg="#f3f4f6")
        
        # Stored auto sync configuration
        config_data = self.load_config_data()
        self.auto_sync_var = tk.BooleanVar(value=config_data.get("auto_sync", False))
        self.auto_backup_conflicts_var = tk.BooleanVar(value=config_data.get("auto_backup_conflicts", False))
        self.auto_lock_var = tk.BooleanVar(value=config_data.get("auto_lock", False))

        # SolidWorks templates/library repository synchronization state
        self._sw_library_sync_lock = threading.Lock()
        self._last_sw_library_sync = 0.0
        self._sw_library_status_text = ""
        
        self.setup_styles()
        self.init_ui()
        
        # Track open files and locked files by us in SolidWorks for auto Lock/Unlock
        self.last_open_files = set()
        self.files_locked_by_us = set()
        # Files locked via the "Lock" button (manual lock) are tracked separately so that
        # the periodic monitor can distinguish them from phantom locks (auto-locks from a
        # previous session or failed auto-unlocks) and avoid auto-unlocking them.
        self.files_manually_locked_by_us = set()
        # While EXPORT/BOM subprocesses are running, suppress the background monitor's
        # automatic LFS Lock attempts.
        # (EXPORT/BOM runners open files in ReadOnly mode, so Lock is unnecessary, and
        #  this prevents the monitor from detecting files opened in the same SolidWorks
        #  instance and attempting unnecessary Locks.)
        self.suppress_auto_lock = False
        self.commit_description_body = ""
        self._history_commit_map = {}
        self._sw_is_running = False
        self._cached_repo_size_str = "-"
        self._cached_repo_size_time = 0.0
        self._cached_repo_size_path = ""

        # Zero-Interference background SolidWorks diff pre-computer
        self.bg_diff_worker = BackgroundDiffWorker(
            get_git_service_cb=lambda: self.git_service,
            get_workspace_path_cb=lambda: self.workspace_path,
            load_config_cb=self.load_config_data,
            is_busy_cb=lambda: (self.bg_tasks_count > 0 or getattr(self, 'suppress_auto_lock', False)),
            get_open_files_cb=lambda: list(getattr(self, 'last_open_files', set())),
            set_suppress_auto_lock_cb=lambda flag: setattr(self, 'suppress_auto_lock', bool(flag)),
            on_status_change_cb=self._on_bg_diff_status_changed,
            log_cb=lambda m: self.write_log(m, "info"),
            is_sw_running_cb=lambda: getattr(self, '_sw_is_running', False),
        )
        
        # Monitor thread for SolidWorks active document status
        self.sw_monitor_active = True
        self.sw_monitor_thread = threading.Thread(target=self._monitor_sw_loop, daemon=True)
        self.sw_monitor_thread.start()
        
        # Read queue regularly
        self.after(100, self.process_queue)
        
        # Trigger Auto Sync after UI load
        self.after(500, self.trigger_auto_sync_if_enabled)

        # Check for GIT4SW self-updates in the background (non-blocking)
        self.update_check_done = False
        self.after(1000, self._start_update_check)

        # Intercept window close (X button) to check for unsaved changes
        self.is_closing = False
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _start_update_check(self):
        """Start a background thread that checks the GIT4SW self-repository for updates."""
        if self.update_check_done:
            return
        self.update_check_done = True
        t = threading.Thread(target=self._update_check_worker, daemon=True)
        t.start()

    def _update_check_worker(self):
        """Background worker: fetch from origin and compare HEAD vs upstream."""
        try:
            script_dir = os.path.dirname(os.path.abspath(__file__))
            git_exe = get_configured_git_exe()

            fetch = subprocess.run(
                [git_exe, "fetch", "origin", "--quiet"],
                cwd=script_dir, capture_output=True, timeout=30
            )
            if fetch.returncode != 0:
                print(f"[Update check] git fetch failed (offline or network error).")
                return

            # Count commits that remote has but local doesn't (behind count)
            behind = subprocess.run(
                [git_exe, "rev-list", "--count", "HEAD..@{u}"],
                cwd=script_dir, capture_output=True, text=True, timeout=10
            )
            if behind.returncode != 0:
                print(f"[Update check] Could not determine local/remote HEAD.")
                return

            try:
                behind_count = int(behind.stdout.strip())
            except ValueError:
                print(f"[Update check] Could not parse behind count.")
                return

            # Only prompt when local is behind remote (remote has newer commits)
            if behind_count <= 0:
                return

            # Update available: show the dialog on the UI thread
            self.task_queue.put(('callback', None, self._show_update_dialog))
        except subprocess.TimeoutExpired:
            print(f"[Update check] Timed out while contacting remote repository.")
        except Exception as e:
            print(f"[Update check] Error: {e}")

    def _show_update_dialog(self):
        """Show the update-available popup (runs on UI thread)."""
        if self.is_closing:
            return

        dialog = tk.Toplevel(self)
        dialog.title("Update Available")
        dialog.geometry("420x170")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.update_idletasks()
        x = (dialog.winfo_screenwidth() - 420) // 2
        y = (dialog.winfo_screenheight() - 170) // 2
        dialog.geometry(f"+{x}+{y}")

        tk.Label(
            dialog,
            text="GIT4SW has been updated.\nWould you like to upgrade?",
            pady=20
        ).pack()

        def on_upgrade():
            dialog.destroy()
            self._perform_upgrade()

        def on_no():
            dialog.destroy()

        btn_frame = tk.Frame(dialog)
        btn_frame.pack(pady=10)

        tk.Button(
            btn_frame, text="Upgrade", width=12,
            command=on_upgrade,
            bg="#059669", fg="white"
        ).pack(side="left", padx=10)

        tk.Button(
            btn_frame, text="No", width=12,
            command=on_no
        ).pack(side="left", padx=10)

        dialog.protocol("WM_DELETE_WINDOW", on_no)
        dialog.grab_set()

    def _perform_upgrade(self):
        """Run git pull in a background thread, then restart the app."""
        script_dir = os.path.dirname(os.path.abspath(__file__))

        def worker():
            try:
                git_exe = get_configured_git_exe()
                pull = subprocess.run(
                    [git_exe, "pull", "origin"],
                    cwd=script_dir, capture_output=True, text=True, timeout=120
                )
                if pull.returncode != 0:
                    err = (pull.stderr or pull.stdout or "").strip()
                    print(f"[Update check] git pull failed:\n{err}")
                    self.task_queue.put(('callback', None, lambda: messagebox.showerror(
                        "Update Failed",
                        f"Failed to update GIT4SW:\n{err}"
                    )))
                    return
                print(f"[Update check] Upgrade successful. Restarting...")
                self.task_queue.put(('callback', None, self._restart_app))
            except subprocess.TimeoutExpired:
                print(f"[Update check] git pull timed out.")
                self.task_queue.put(('callback', None, lambda: messagebox.showerror(
                    "Update Failed", "git pull timed out."
                )))
            except Exception as e:
                print(f"[Update check] Upgrade error: {e}")
                self.task_queue.put(('callback', None, lambda: messagebox.showerror(
                    "Update Failed", f"Failed to update GIT4SW:\n{e}"
                )))

        t = threading.Thread(target=worker, daemon=True)
        t.start()

    def _restart_app(self):
        """Restart the GIT4SW program with the same arguments."""
        if self.is_closing:
            return
        script_dir = os.path.dirname(os.path.abspath(__file__))
        main_py = os.path.join(script_dir, "main.py")
        try:
            subprocess.Popen([sys.executable, main_py] + sys.argv[1:], cwd=script_dir)
        except Exception as e:
            print(f"[Update check] Failed to restart: {e}")
            return
        self.is_closing = True
        self.destroy()

    def setup_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        
        # Configure Colors
        bg_color = "#f3f4f6"
        card_color = "#ffffff"
        accent_color = "#059669" # Deep Green (highly visible on light bg)
        text_color = "#1f2937"
        
        # Styles
        style.configure("TFrame", background=bg_color)
        style.configure("Card.TFrame", background=card_color, relief="solid", borderwidth=1, bordercolor="#e5e7eb")
        style.configure("TLabel", background=bg_color, foreground=text_color)
        style.configure("Card.TLabel", background=card_color, foreground=text_color)
        style.configure("Title.TLabel", background=bg_color, foreground=accent_color, font=("TkDefaultFont", 14, "bold"))
        style.configure("CardTitle.TLabel", background=card_color, foreground=accent_color, font=("TkDefaultFont", 11, "bold"))
        
        # Buttons
        style.configure("TButton", padding=6, background="#e5e7eb", foreground="#1f2937", borderwidth=0)
        style.map("TButton",
                  background=[("active", "#d1d5db"), ("disabled", "#f3f4f6")],
                  foreground=[("active", "#111827"), ("disabled", "#9ca3af")])
                  
        style.configure("Primary.TButton", padding=6, background="#059669", foreground="#ffffff", borderwidth=0)
        style.map("Primary.TButton",
                  background=[("active", "#047857"), ("disabled", "#f3f4f6")],
                  foreground=[("active", "#ffffff"), ("disabled", "#9ca3af")])
                  
        # [Fix] Added dedicated style for Make my branch (when disabled, both background and text are white)
        style.configure("MakeBranch.TButton", padding=6, background="#059669", foreground="#ffffff", borderwidth=0)
        style.map("MakeBranch.TButton",
                  background=[("active", "#047857"), ("disabled", "#ffffff")],
                  foreground=[("active", "#ffffff"), ("disabled", "#ffffff")])

        style.configure("Danger.TButton", padding=6, background="#ef4444", foreground="#ffffff", borderwidth=0)
        style.map("Danger.TButton",
                  background=[("active", "#dc2626"), ("disabled", "#fee2e2")],
                  foreground=[("active", "#ffffff"), ("disabled", "#f87171")])

        # BOM Button Style
        style.configure("BOM.TButton", padding=6, background="#e5e7eb", foreground="#1f2937", borderwidth=0)
        style.map("BOM.TButton",
                  background=[("active", "#d1d5db"), ("disabled", "#e5e7eb")],
                  foreground=[("active", "#111827"), ("disabled", "#9ca3af")])

        # Diff Button Style
        style.configure("Diff.TButton", padding=6, background="#e5e7eb", foreground="#1f2937", borderwidth=0)
        style.map("Diff.TButton",
                  background=[("active", "#d1d5db"), ("disabled", "#e5e7eb")],
                  foreground=[("active", "#111827"), ("disabled", "#9ca3af")])

        # Progressbar (Emerald green theme)
        style.configure("Custom.Horizontal.TProgressbar",
                        thickness=14,
                        troughcolor="#e5e7eb",    # progress bar background (light gray)
                        background="#059669",     # progress bar fill (emerald green)
                        lightcolor="#059669",
                        darkcolor="#059669",
                        bordercolor="#d1d5db")

        # Treeview (Modern styling)
        style.configure("Treeview", 
                        background=card_color, 
                        fieldbackground=card_color, 
                        foreground=text_color,
                        font="TkDefaultFont",
                        rowheight=20)
        style.map("Treeview", 
                  background=[("selected", "#e5e7eb")],
                  foreground=[("selected", "#111827")])
        style.configure("Treeview.Heading", 
                        background="#f3f4f6", 
                        foreground="#374151", 
                        font="TkDefaultFont",
                        borderwidth=1,
                        relief="flat")

        # Combobox (matches Entry / Card style)
        style.configure("TCombobox",
                        fieldbackground="#ffffff",
                        background="#e5e7eb",
                        foreground="#1f2937",
                        selectbackground="#d1fae5",
                        selectforeground="#065f46",
                        borderwidth=1,
                        relief="solid",
                        padding=4)
        style.map("TCombobox",
                  fieldbackground=[("readonly", "#ffffff"), ("disabled", "#f3f4f6")],
                  foreground=[("disabled", "#9ca3af")],
                  background=[("active", "#d1d5db"), ("readonly", "#e5e7eb")])
        # Combobox listbox colors
        self.option_add("*TCombobox*Listbox.background", "#ffffff")
        self.option_add("*TCombobox*Listbox.foreground", "#1f2937")
        self.option_add("*TCombobox*Listbox.selectBackground", "#d1fae5")
        self.option_add("*TCombobox*Listbox.selectForeground", "#065f46")

        # Entry (ensure no gray border/padding bleeds through on card backgrounds)
        style.configure("TEntry",
                        fieldbackground="#ffffff",
                        background="#ffffff",
                        foreground="#1f2937",
                        insertcolor="#1f2937",
                        borderwidth=1,
                        relief="solid",
                        padding=4)
        style.map("TEntry",
                  fieldbackground=[("disabled", "#f3f4f6"), ("readonly", "#f9fafb")],
                  foreground=[("disabled", "#9ca3af")])

        # TScrollbar (Modern flat styling)
        style.configure("TScrollbar",
                        troughcolor="#f3f4f6",      # Soft light track color
                        background="#d1d5db",       # Flat soft grey thumb
                        bordercolor="#f3f4f6",      # Same as track to hide border lines
                        lightcolor="#d1d5db",       # Same as thumb to make it flat
                        darkcolor="#d1d5db",        # Same as thumb to make it flat
                        arrowcolor="#4b5563",       # Subtle arrow color
                        gripcount=0,                # No vertical ridges
                        arrowsize=11)
        style.map("TScrollbar",
                  background=[("active", "#9ca3af"), ("disabled", "#f3f4f6")],
                  arrowcolor=[("active", "#111827")])

    def init_ui(self):
        # Master Layout (Sidebar + Stacked content frame)
        self.main_container = tk.Frame(self, bg="#f3f4f6")
        self.main_container.pack(fill="both", expand=True, side="top")
        
        # Log Box at bottom
        self.log_container = ttk.Frame(self, style="Card.TFrame")
        self.log_container.pack(fill="x", side="bottom", padx=0, pady=0)
        
        log_header = tk.Frame(self.log_container, bg="#ffffff")
        log_header.pack(fill="x", padx=12, pady=(6, 2))
        
        lbl_log_title = ttk.Label(log_header, text="System Log", style="CardTitle.TLabel")
        lbl_log_title.pack(side="left")
        

        
        btn_clear_log = tk.Button(
            log_header,
            text="Clear",
            command=self.clear_log,
            font=("TkDefaultFont", 9, "bold"),
            bg="#e5e7eb",
            fg="#1f2937",
            activebackground="#d1d5db",
            activeforeground="#111827",
            bd=0,
            relief="flat",
            padx=12,
            pady=3,
            cursor="hand2"
        )
        btn_clear_log.pack(side="right")
        
        self.btn_terminate = tk.Button(
            log_header,
            text="Terminate",
            command=self.terminate_git_operations,
            font=("TkDefaultFont", 9, "bold"),
            bd=0,
            relief="flat",
            padx=12,
            pady=3
        )
        self.btn_terminate.pack(side="right", padx=(0, 8))
        self.update_terminate_btn_state(False)
        
        # Status indicator: Red = Working/Busy, Green = Idle
        self.lbl_status_indicator = tk.Label(log_header, text="● Idle", fg="#10b981", bg="#ffffff", font="TkDefaultFont")
        self.lbl_status_indicator.pack(side="right", padx=(0, 15))
        
        log_body = tk.Frame(self.log_container, bg="#ffffff")
        log_body.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        
        self.txt_log = tk.Text(log_body, height=4, bg="#f9fafb", fg="#1f2937", font="TkDefaultFont",
                              relief="flat", highlightthickness=1, highlightbackground="#e5e7eb", highlightcolor="#059669")
        self.txt_log.pack(side="left", fill="both", expand=True)
        
        scrollbar = ttk.Scrollbar(log_body, orient="vertical", command=self.txt_log.yview)
        scrollbar.pack(side="right", fill="y")
        self.txt_log.config(yscrollcommand=scrollbar.set)
        self.txt_log.config(state="disabled")
        
        # 1. Sidebar Frame
        sidebar = tk.Frame(self.main_container, bg="#ffffff", width=200, bd=0)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        
        # Sidebar Font: 2 points larger than TkDefaultFont, bold
        default_f = tkfont.nametofont("TkDefaultFont")
        sz = default_f.cget("size")
        new_size = sz + 2 if sz > 0 else sz - 2
        self.sidebar_font = tkfont.Font(family=default_f.cget("family"), size=new_size, weight="bold")
        
        # Sidebar Menu Buttons
        self.btn_dash = tk.Button(sidebar, text=" 📊 Dashboard", fg="#374151", bg="#e5e7eb", activebackground="#d1d5db", activeforeground="#111827",
                               font=self.sidebar_font, bd=0, anchor="w", padx=20, command=lambda: self.switch_view(0))
        self.btn_dash.pack(fill="x", pady=(24, 4))
        
        self.btn_files = tk.Button(sidebar, text=" 📁 File Manager", fg="#374151", bg="#e5e7eb", activebackground="#d1d5db", activeforeground="#111827",
                               font=self.sidebar_font, bd=0, anchor="w", padx=20, command=lambda: self.switch_view(1))
        self.btn_files.pack(fill="x", pady=4)
        
        self.btn_history = tk.Button(sidebar, text=" 📜 History log", fg="#374151", bg="#e5e7eb", activebackground="#d1d5db", activeforeground="#111827",
                                font=self.sidebar_font, bd=0, anchor="w", padx=20, command=lambda: self.switch_view(2))
        self.btn_history.pack(fill="x", pady=4)
        
        # Preview Canvas Container (4:3 ratio) - hidden by default
        self.preview_container = tk.Frame(sidebar, bg="#ffffff", bd=0)
        self.preview_canvas = tk.Canvas(self.preview_container, width=180, height=135, bg="#ffffff", bd=0, highlightthickness=0, cursor="hand2")
        self.preview_canvas.pack(fill="both", expand=True)
        self.preview_canvas.bind("<Button-1>", self.on_preview_clicked)
               
        self.btn_about = tk.Button(sidebar, text=" 💬 About", fg="#374151", bg="#e5e7eb", activebackground="#d1d5db", activeforeground="#111827",
                               font=self.sidebar_font, bd=0, anchor="w", padx=20, command=lambda: self.switch_view(6))
        self.btn_about.pack(fill="x", side="bottom", pady=(4, 24))

        self.btn_help = tk.Button(sidebar, text=" 💡 Help", fg="#374151", bg="#e5e7eb", activebackground="#d1d5db", activeforeground="#111827",
                               font=self.sidebar_font, bd=0, anchor="w", padx=20, command=lambda: self.switch_view(5))
        self.btn_help.pack(fill="x", side="bottom", pady=4)

        self.btn_config = tk.Button(sidebar, text=" ⚙️ Config", fg="#374151", bg="#e5e7eb", activebackground="#d1d5db", activeforeground="#111827",
                                font=self.sidebar_font, bd=0, anchor="w", padx=20, command=lambda: self.switch_view(4))
        self.btn_config.pack(fill="x", side="bottom", pady=4)

        self.btn_maintainer = tk.Button(sidebar, text=" 👤 Maintainer", fg="#374151", bg="#e5e7eb", activebackground="#d1d5db", activeforeground="#111827",
                                    font=self.sidebar_font, bd=0, anchor="w", padx=20, command=lambda: self.switch_view(3))
        self.btn_maintainer.pack(fill="x", side="bottom", pady=4)
        
        # Divider Line
        divider = tk.Frame(self.main_container, bg="#e5e7eb", width=1)
        divider.pack(side="left", fill="y")
        
        # 2. Main content pages container (stacked widgets using Frame grid show/hide)
        self.content_frame = tk.Frame(self.main_container, bg="#f3f4f6")
        self.content_frame.pack(side="right", fill="both", expand=True)
        
        self.views = []
        self.views.append(self.create_dashboard_view())
        self.views.append(self.create_file_manager_view())
        self.views.append(self.create_history_view())
        self.views.append(self.create_maintainer_view())
        self.views.append(self.create_config_view())
        self.views.append(self.create_help_view())
        self.views.append(self.create_about_view())
        
        self.switch_view(0)

    def write_log(self, message, msg_type="info"):
        """Appends a message to the bottom log text box.
        msg_type can be: 'info', 'warning', 'error', 'success'
        """
        import threading
        if threading.current_thread() is not threading.main_thread():
            self.task_queue.put(('log', (message, msg_type), None))
            return

        import datetime
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        prefix = f"[{timestamp}] "
        
        # Map prefix style/color
        if msg_type == "success":
            tag = "🟢 SUCCESS: "
            tag_name = "success"
        elif msg_type == "error":
            tag = "🔴 ERROR: "
            tag_name = "error"
        elif msg_type == "warning":
            tag = "⚠️ WARNING: "
            tag_name = "warning"
        else:
            tag = "ℹ️ INFO: "
            tag_name = "info"
            
        self.txt_log.config(state="normal")
        # Insert timestamp with a neutral tag
        self.txt_log.insert("end", prefix, "timestamp")
        # Insert tag with colored style
        self.txt_log.insert("end", tag, tag_name)
        # Insert actual message
        self.txt_log.insert("end", f"{message}\n")
        
        # Configure tags (if not already done)
        self.txt_log.tag_config("timestamp", foreground="#6b7280")
        self.txt_log.tag_config("info", foreground="#3b82f6")
        self.txt_log.tag_config("success", foreground="#10b981")
        self.txt_log.tag_config("warning", foreground="#f59e0b")
        self.txt_log.tag_config("error", foreground="#ef4444")
        
        # Auto-scroll to end
        self.txt_log.see("end")
        self.txt_log.config(state="disabled")
        
    def clear_log(self):
        self.txt_log.config(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.config(state="disabled")

    def update_terminate_btn_state(self, is_enabled):
        if not hasattr(self, 'btn_terminate'):
            return
        if is_enabled:
            self.btn_terminate.config(
                state="normal",
                bg="#ef4444",      # Vibrant red background
                fg="#ffffff",      # White text
                activebackground="#dc2626",
                activeforeground="#ffffff",
                cursor="hand2"
            )
        else:
            self.btn_terminate.config(
                state="disabled",
                bg="#fee2e2",      # Very light red/pink background (visually light/disabled)
                fg="#f87171",      # Light red text
                cursor=""
            )

    def terminate_git_operations(self):
        self.write_log("🔴 Terminating active Git operations...", "warning")
        
        import os
        import subprocess
        
        terminated_pids = []
        
        # 1. Terminate manually tracked Popen processes from git_service
        try:
            from git_service import terminate_all_processes
            pids = terminate_all_processes()
            terminated_pids.extend(pids)
        except Exception as e:
            print(f"Error terminating tracked processes: {e}")
            
        # 2. Terminate any child processes of the current process via taskkill
        try:
            parent_pid = os.getpid()
            cmd = ["powershell", "-NoProfile", "-Command", 
                   f"Get-CimInstance Win32_Process -Filter 'ParentProcessId = {parent_pid}' | Select-Object -ExpandProperty ProcessId"]
            res = subprocess.run(cmd, capture_output=True, text=True, check=False)
            
            for line in res.stdout.strip().splitlines():
                line = line.strip()
                if line.isdigit():
                    child_pid = int(line)
                    # Forcefully terminate child process and all its children recursively
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(child_pid)], capture_output=True, check=False)
                    terminated_pids.append(child_pid)
        except Exception as e:
            print(f"Error terminating child processes via taskkill: {e}")
            
        # 3. Clean up the set of terminated PIDs
        terminated_pids = sorted(list(set(terminated_pids)))
        
        # 4. Print results
        if terminated_pids:
            pids_str = ", ".join(map(str, terminated_pids))
            self.write_log(f"🟢 Terminated {len(terminated_pids)} active subprocess tree(s) (PIDs: {pids_str}).", "success")
        else:
            self.write_log("ℹ️ No active Git processes found to terminate.", "info")
            
        # 5. Clean up leftover .git/ temporary files (lock files, merge state, etc.)
        try:
            from git_service import cleanup_git_temp_files
            if hasattr(self, 'git_service') and self.git_service:
                cleanup_git_temp_files(self.git_service.repo_path)
                self.write_log("🧹 Cleaned up leftover .git/ temporary files from interrupted operations.", "success")
        except Exception as e:
            print(f"Error cleaning up .git/ temp files: {e}")

        # 6. Reset the background task counter and status indicator
        self.pending_button_tasks.clear()
        self.bg_tasks_count = 0
        self.lbl_status_indicator.config(text="● Idle", fg="#10b981")
        self.update_terminate_btn_state(False)
        
        # Re-enable all UI buttons
        is_repo = self.git_service.is_git_repo()
        self.btn_lock.config(text="Lock")
        if is_repo:
            self.btn_lock.state(["!disabled"])
            self.btn_unlock.state(["!disabled"])
            self.btn_force_unlock.state(["!disabled"])
            self.btn_save_ver.state(["!disabled"])
            self.btn_save_all.state(["!disabled"])
            self.btn_sync.state(["!disabled"])
            if hasattr(self, 'btn_cleanup_lfs'):
                self.btn_cleanup_lfs.state(["!disabled"])
            self.btn_merge.state(["!disabled"])
            self.btn_discard.state(["!disabled"])
                        # Re-adjust Lock/Unlock/Discard buttons based on file list status
            self.update_button_states_by_file_list()
        else:
            self.btn_lock.state(["disabled"])
            self.btn_unlock.state(["disabled"])
            self.btn_force_unlock.state(["disabled"])
            self.btn_save_ver.state(["disabled"])
            self.btn_save_all.state(["disabled"])
            self.btn_sync.state(["disabled"])
            if hasattr(self, 'btn_cleanup_lfs'):
                self.btn_cleanup_lfs.state(["disabled"])
            self.btn_merge.state(["disabled"])
            self.btn_discard.state(["disabled"])
            
        self.btn_save_ver.config(text="Upload Selected File Version")
        self.btn_save_all.config(text="Upload Every Files Version")
        self.btn_sync.config(text="Get Latest Version (Sync)")
        self.btn_restore.state(["!disabled"])
        self.btn_restore_latest.state(["!disabled"])
        self.btn_edrawings.state(["!disabled"])
        self.btn_solidworks.state(["!disabled"])
        
        # Refresh dashboard and file list
        self.refresh_dashboard()
        self.refresh_file_list()

    def update_repo_branch_info(self):
        if not self.git_service or not self.git_service.is_git_repo():
            self.title("GIT4SW")
            return
            
        repo_name = os.path.basename(self.workspace_path)
        
        # Get active branch name
        branch_name = self.git_service.get_current_branch()
        if not branch_name:
            # Maybe detached HEAD
            commit_hash = self.git_service.get_current_commit_hash()
            if commit_hash:
                branch_name = f"Detached: {commit_hash}"
            else:
                branch_name = "Unknown"
                
        self.title(f"{repo_name} @ {branch_name}")

    def increment_tasks(self):
        self.task_queue.put(('bg_task_start', None, None))

    def decrement_tasks(self):
        self.task_queue.put(('bg_task_end', None, None))

    def switch_view(self, index):
        self.current_view_index = index
        # Update sidebar button colors based on active view
        buttons = {
            0: self.btn_dash,
            1: self.btn_files,
            2: self.btn_history,
            3: self.btn_maintainer,
            4: self.btn_config,
            5: self.btn_help,
            6: self.btn_about
        }
        for idx, btn in buttons.items():
            if idx == index:
                btn.config(bg="#059669", fg="#ffffff", activebackground="#047857", activeforeground="#ffffff")
            else:
                btn.config(bg="#e5e7eb", fg="#374151", activebackground="#d1d5db", activeforeground="#111827")

        for idx, view in enumerate(self.views):
            if idx == index:
                view.pack(fill="both", expand=True)
                # Refresh views upon entry
                if idx == 0:
                    self.refresh_dashboard()
                elif idx == 1:
                    self.refresh_file_list()
                elif idx == 2:
                    self.refresh_history()
                elif idx == 4:
                    self.refresh_config_view()
                elif idx == 5:
                    self.refresh_help_view()
            else:
                view.pack_forget()

        # Refresh CAD preview
        self.on_file_selected_change()

    def check_and_load_config(self):
        config_path = self.config_path
        config_dir = os.path.dirname(config_path)
        template_path = os.path.join(config_dir, "config.json.template")
        if not os.path.exists(config_path) and os.path.exists(template_path):
            try:
                with open(template_path, "r", encoding="utf-8") as f:
                    config_data = json.load(f)
                with open(config_path, "w", encoding="utf-8") as f:
                    json.dump(config_data, f, indent=4, ensure_ascii=False)
                
                template_ws = config_data.get("workspace_path", "")
                if template_ws and os.path.isdir(template_ws):
                    self.workspace_path = template_ws
            except Exception as e:
                print(f"Error copying template to config: {e}")

    def load_config_data(self):
        config_path = self.config_path
        config_dir = os.path.dirname(config_path)
        template_path = os.path.join(config_dir, "config.json.template")
        config_data = {}
        
        # 1. If config.json doesn't exist, read template
        if not os.path.exists(config_path):
            if os.path.exists(template_path):
                try:
                    with open(template_path, "r", encoding="utf-8") as f:
                        config_data = json.load(f)
                    # Save it immediately as config.json
                    with open(config_path, "w", encoding="utf-8") as f:
                        json.dump(config_data, f, indent=4, ensure_ascii=False)
                    self.write_log(f"Config file did not exist. Loaded from template and saved.", "info")
                except Exception as e:
                    self.write_log(f"Failed to load/apply from template: {e}", "error")
            else:
                self.write_log("Neither config file nor template exists.", "error")
        else:
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config_data = json.load(f)
            except Exception as e:
                self.write_log(f"Failed to read config file: {e}", "error")
                
        # Normalize string representations of lists/dicts back to native Python types
        # (handles legacy config.json where commit_messages/column_order/llm_params were saved as strings)
        for list_key in ("commit_messages", "column_order"):
            val = config_data.get(list_key)
            if isinstance(val, str) and val.startswith('['):
                try:
                    parsed = ast.literal_eval(val)
                    if isinstance(parsed, list):
                        config_data[list_key] = parsed
                except Exception:
                    pass

        llm_params_val = config_data.get("llm_params")
        if isinstance(llm_params_val, str) and llm_params_val.strip().startswith('{'):
            try:
                parsed = json.loads(llm_params_val)
                if isinstance(parsed, dict):
                    config_data["llm_params"] = parsed
            except Exception:
                try:
                    parsed = ast.literal_eval(llm_params_val)
                    if isinstance(parsed, dict):
                        config_data["llm_params"] = parsed
                except Exception:
                    pass

        for bool_key in ("llm_verify_ssl", "auto_bg_diff"):
            bval = config_data.get(bool_key)
            if isinstance(bval, str):
                config_data[bool_key] = bval.strip().lower() not in ("false", "0", "no")

        # Populate missing LLM defaults in memory so existing config.json users see them immediately
        for llm_k, llm_v in DEFAULT_LLM_CONFIG.items():
            if llm_k not in config_data:
                config_data[llm_k] = copy.deepcopy(llm_v)

        # SolidWorks templates/library repository (kept in a dedicated Git repo).
        # The key is only defaulted when it is completely absent, so that clearing
        # the URL explicitly disables the automatic library management.
        if "sw_library_repo_url" not in config_data:
            config_data["sw_library_repo_url"] = DEFAULT_SW_LIBRARY_REPO_URL
        if not str(config_data.get("sw_library_local_path") or "").strip():
            config_data["sw_library_local_path"] = resolve_sw_library_local_path(config_data)

        return config_data

    def create_config_view(self):
        view = ttk.Frame(self.content_frame)
        
        card = ttk.Frame(view, style="Card.TFrame")
        card.pack(fill="both", expand=True, padx=16, pady=4)
        
        # Container to hold layout
        container = tk.Frame(card, bg="#ffffff")
        container.pack(fill="both", expand=True, padx=16, pady=(8, 12))

        # Scrollable canvas wrapper so expanded Git + LLM config fields never clip off-screen
        scroll_wrap = tk.Frame(container, bg="#ffffff")
        scroll_wrap.pack(fill="both", expand=True)

        self.config_canvas = tk.Canvas(scroll_wrap, bg="#ffffff", highlightthickness=0, bd=0)
        cfg_vsb = ttk.Scrollbar(scroll_wrap, orient="vertical", command=self.config_canvas.yview)
        self.config_canvas.configure(yscrollcommand=cfg_vsb.set)
        cfg_vsb.pack(side="right", fill="y")
        self.config_canvas.pack(side="left", fill="both", expand=True)

        self.config_fields_frame = tk.Frame(self.config_canvas, bg="#ffffff")
        self._config_canvas_window = self.config_canvas.create_window(
            (0, 0), window=self.config_fields_frame, anchor="nw"
        )

        def _on_cfg_frame_configure(_e):
            self.config_canvas.configure(scrollregion=self.config_canvas.bbox("all"))

        def _on_cfg_canvas_configure(e):
            self.config_canvas.itemconfigure(self._config_canvas_window, width=e.width)

        self.config_fields_frame.bind("<Configure>", _on_cfg_frame_configure)
        self.config_canvas.bind("<Configure>", _on_cfg_canvas_configure)

        def _on_cfg_mousewheel(e):
            try:
                if self.config_canvas.winfo_ismapped():
                    self.config_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units")
            except Exception:
                pass

        self.config_canvas.bind("<Enter>", lambda _e: self.config_canvas.bind_all("<MouseWheel>", _on_cfg_mousewheel))
        self.config_canvas.bind("<Leave>", lambda _e: self.config_canvas.unbind_all("<MouseWheel>"))
        
        # Save Button Frame at bottom
        btn_frm = tk.Frame(container, bg="#ffffff")
        btn_frm.pack(fill="x", side="bottom", pady=(12, 0))
        
        self.btn_save_config = ttk.Button(btn_frm, text="Save Configuration", style="Primary.TButton", command=self.save_config_from_view)
        self.btn_save_config.pack(side="left")
        
        self.btn_edit_config = ttk.Button(btn_frm, text="Edit", command=self.edit_config_file)
        self.btn_edit_config.pack(side="left", padx=(8, 0))

        self.btn_edit_prompt = ttk.Button(btn_frm, text="Edit Prompt", command=self.edit_llm_prompt_file)
        self.btn_edit_prompt.pack(side="left", padx=(8, 0))

        self.btn_test_llm = ttk.Button(btn_frm, text="Test LLM", command=self.test_llm_connection_from_view)
        self.btn_test_llm.pack(side="left", padx=(8, 0))
        
        self.config_entries = {}
        
        return view

    # Grouping of the Config view fields.  Each entry is
    # (section title, one-line description, tuple of config keys).
    CONFIG_SECTIONS = (
        (
            "🧰 Executables & Paths",
            "Programs launched by GIT4SW: the Git/Git-LFS binaries and the CAD viewers.",
            ("git_path", "git-lfs_path", "solidworks_path", "edrawings_path"),
        ),
        (
            "🔗 Git Server & Repository",
            "Remote server type and credentials, plus the default folder used when cloning or creating repositories.",
            ("git_server_type", "gitea_url", "git_token", "default_local_path", "organization_name"),
        ),
        (
            "📚 SolidWorks Templates / Library",
            "Separate Git repository holding SolidWorks templates, design libraries and settings. "
            "It is cloned automatically when missing and kept up to date on every Sync.",
            ("sw_library_repo_url", "sw_library_local_path"),
        ),
        (
            "🤖 LLM Assist (Commit Messages)",
            "Model endpoint used to draft version descriptions from the CAD changes that were made.",
            (
                "llm_provider", "llm_api_style", "llm_base_url", "llm_model", "llm_api_key",
                "llm_timeout_sec", "llm_verify_ssl", "llm_params", "llm_prompt_file",
                "llm_custom_instructions",
            ),
        ),
    )

    # Keys that are edited elsewhere (Dashboard checkboxes) or intentionally hidden.
    # `commit_messages` and `column_order` are internal list values used by the
    # version-description combo box and the BOM exporter; they are edited through
    # the raw config.json ("Edit" button) instead of a single-line text field.
    CONFIG_HIDDEN_KEYS = (
        "workspace_path", "auto_sync", "auto_backup_conflicts", "auto_lock",
        "imagemagick_path", "commit_messages", "column_order",
    )

    # Keys that belong to the "Advanced" catch-all section and are shown first there.
    CONFIG_ADVANCED_KEYS = ("auto_bg_diff",)

    def _build_config_section(self, title, description):
        """Create a titled group panel inside the Config view and return its field grid."""
        section = tk.Frame(self.config_fields_frame, bg="#ffffff", bd=0,
                           highlightthickness=1, highlightbackground="#e5e7eb")

        header = tk.Frame(section, bg="#f9fafb")
        header.pack(fill="x")
        tk.Frame(header, bg="#059669", width=4).pack(side="left", fill="y")
        tk.Label(
            header, text=title, bg="#f9fafb", fg="#059669", anchor="w",
            # Section headers: previous size (10) scaled by 1.2.
            font=("TkDefaultFont", 12, "bold"),
        ).pack(side="left", padx=(8, 0), pady=(6, 5))

        if description:
            tk.Label(
                section, text=description, bg="#ffffff", fg="#6b7280", anchor="w",
                justify="left", font=("TkDefaultFont", 8), wraplength=820,
            ).pack(fill="x", padx=12, pady=(6, 0))

        body = tk.Frame(section, bg="#ffffff")
        body.pack(fill="x", padx=12, pady=(4, 10))
        # A shared minimum label width keeps the input fields aligned across sections.
        body.columnconfigure(0, weight=0, minsize=210)
        body.columnconfigure(1, weight=1)
        body.columnconfigure(2, weight=0)

        section.pack(fill="x", expand=False, pady=(0, 10))
        return body

    def _render_config_field(self, parent, key, val, row, config_data, display_names, find_targets):
        """Render a single label + input (+ optional action button) row."""
        display_name = display_names.get(key, key.replace("_", " ").title())

        lbl = ttk.Label(parent, text=f"{display_name}:",
                        # Variable names: previous size (9) scaled by 1.2.
                        font=("TkDefaultFont", 11, "bold"),
                        anchor="w", background="#ffffff")
        lbl.grid(row=row, column=0, padx=(0, 10), pady=2, sticky="w")

        if key in find_targets:
            cb = ttk.Combobox(parent, state="readonly", width=60)
            cb.set(str(val))
            cb.grid(row=row, column=1, padx=0, pady=2, sticky="ew")
            self.config_entries[key] = cb
            self.config_combos[key] = cb

            if val and not os.path.exists(str(val)):
                cb.configure(foreground="#ef4444")
            else:
                cb.configure(foreground="#1f2937")
            def _on_select(_e, c=cb):
                if c.get() and os.path.exists(c.get()):
                    c.configure(foreground="#1f2937")
                else:
                    c.configure(foreground="#ef4444")
            cb.bind("<<ComboboxSelected>>", _on_select)

            btn = ttk.Button(parent, text="Find", width=6,
                             command=lambda k=key, t=find_targets[key]: self.find_executable(k, t))
            btn.grid(row=row, column=2, padx=(8, 0), pady=2, sticky="w")
            self.config_find_btns[key] = btn
        elif key == "git_server_type":
            cb = ttk.Combobox(parent, state="readonly", width=20)
            cb['values'] = ["github", "gitea"]
            cb.set(str(val) if str(val) in ("github", "gitea") else "github")
            cb.grid(row=row, column=1, padx=0, pady=2, sticky="w")
            self.config_entries[key] = cb
            cb.bind("<<ComboboxSelected>>", self._on_git_server_type_changed)
        elif key == "llm_api_style":
            cb = ttk.Combobox(parent, state="readonly", width=20)
            cb['values'] = ["openai", "gemini", "anthropic", "disabled"]
            cur_style = str(val).strip().lower()
            cb.set(cur_style if cur_style in ("openai", "gemini", "anthropic", "disabled") else "openai")
            cb.grid(row=row, column=1, padx=0, pady=2, sticky="w")
            self.config_entries[key] = cb
        elif key in ("llm_verify_ssl", "auto_bg_diff"):
            cb = ttk.Combobox(parent, state="readonly", width=12)
            cb['values'] = ["true", "false"]
            b_str = "true" if (val is True or str(val).strip().lower() == "true") else "false"
            cb.set(b_str)
            cb.grid(row=row, column=1, padx=0, pady=2, sticky="w")
            self.config_entries[key] = cb
        elif key == "gitea_url":
            ent = ttk.Entry(parent)
            server_type = config_data.get("git_server_type", "github")
            if server_type == "github":
                ent.insert(0, "https://github.com")
                ent.config(state="disabled", foreground="#9ca3af")
            else:
                ent.insert(0, str(val) if val else "")
            ent.grid(row=row, column=1, padx=0, pady=2, sticky="ew")
            self.config_entries[key] = ent
            self._gitea_url_entry = ent
        elif key in ("default_local_path", "sw_library_local_path"):
            ent = ttk.Entry(parent)
            ent.insert(0, str(val))
            ent.grid(row=row, column=1, padx=0, pady=2, sticky="ew")
            self.config_entries[key] = ent
            btn = ttk.Button(parent, text="Find", width=6,
                             command=lambda k=key: self._browse_directory(k))
            btn.grid(row=row, column=2, padx=(8, 0), pady=2, sticky="w")
            self.config_find_btns[key] = btn
        elif key == "llm_prompt_file":
            ent = ttk.Entry(parent)
            ent.insert(0, str(val))
            ent.grid(row=row, column=1, padx=0, pady=2, sticky="ew")
            self.config_entries[key] = ent
            btn = ttk.Button(parent, text="Edit", width=6,
                             command=self.edit_llm_prompt_file)
            btn.grid(row=row, column=2, padx=(8, 0), pady=2, sticky="w")
        elif key == "llm_params":
            ent = ttk.Entry(parent)
            if isinstance(val, dict):
                ent.insert(0, json.dumps(val, ensure_ascii=False))
            else:
                ent.insert(0, str(val))
            ent.grid(row=row, column=1, padx=0, pady=2, sticky="ew")
            self.config_entries[key] = ent
        elif key == "llm_api_key":
            ent = ttk.Entry(parent, show="*")
            ent.insert(0, str(val) if val else "")
            ent.grid(row=row, column=1, padx=0, pady=2, sticky="ew")
            self.config_entries[key] = ent
            _, key_src = resolve_api_key(config_data, extra_search_dirs=[self.workspace_path])
            src_text = f"({key_src})" if key_src != "none" else "(optional)"
            lbl_src = ttk.Label(parent, text=src_text, foreground="#6b7280", background="#ffffff")
            lbl_src.grid(row=row, column=2, padx=(8, 0), pady=2, sticky="w")
        else:
            ent = ttk.Entry(parent)
            ent.insert(0, str(val))
            ent.grid(row=row, column=1, padx=0, pady=2, sticky="ew")
            self.config_entries[key] = ent

    def _bind_config_mousewheel(self, widget):
        """Route the mouse wheel over any Config field to the scrollable canvas."""
        if not isinstance(widget, ttk.Combobox):
            widget.bind("<MouseWheel>", self._on_config_mousewheel)
        for child in widget.winfo_children():
            self._bind_config_mousewheel(child)

    def _on_config_mousewheel(self, event):
        try:
            if self.config_canvas.winfo_ismapped():
                self.config_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except Exception:
            pass

    def refresh_config_view(self):
        for widget in self.config_fields_frame.winfo_children():
            widget.destroy()

        self.config_entries.clear()
        self.config_combos = {}
        self.config_find_btns = {}
        self._config_section_map = {}

        config_data = self.load_config_data()
        if not config_data:
            return

        display_names = {
            "git_path": "Git Path",
            "git-lfs_path": "Git-Lfs Path",
            "solidworks_path": "Solidworks Path",
            "edrawings_path": "eDrawings Path",
            "git_server_type": "Git Server Type",
            "gitea_url": "Git Server URL",
            "git_token": "Git Token",
            "default_local_path": "Default Local Path",
            "organization_name": "Organization / Namespace",
            "sw_library_repo_url": "Repo URL",
            "sw_library_local_path": "Local Path",
            "llm_provider": "LLM Provider",
            "llm_api_style": "LLM API Style",
            "llm_base_url": "LLM Base URL",
            "llm_model": "LLM Model",
            "llm_api_key": "LLM API Key (or .env)",
            "llm_timeout_sec": "LLM Timeout (sec)",
            "llm_verify_ssl": "LLM Verify SSL",
            "llm_params": "LLM Extra Params (JSON)",
            "llm_prompt_file": "LLM Prompt File",
            "llm_custom_instructions": "LLM Custom Instructions",
            "auto_bg_diff": "Auto Background Diff",
        }

        find_targets = {
            "git_path": "git.exe",
            "git-lfs_path": "git-lfs.exe",
            "solidworks_path": "SLDWORKS.exe",
            "edrawings_path": "eDrawings.exe",
        }

        if "github_token" in config_data and "git_token" not in config_data:
            config_data["git_token"] = config_data["github_token"]

        self._gitea_url_entry = None
        rendered = set()

        # 1) Render the well-known groups.
        for title, description, keys in self.CONFIG_SECTIONS:
            present = [k for k in keys if k in config_data]
            if not present:
                continue
            body = self._build_config_section(title, description)
            for row, key in enumerate(present):
                self._render_config_field(
                    body, key, config_data[key], row, config_data, display_names, find_targets
                )
                rendered.add(key)
            self._config_section_map[title] = present

        # 2) Everything else (plus background options) goes into "Advanced".
        leftovers = [k for k in self.CONFIG_ADVANCED_KEYS if k in config_data and k not in rendered]
        for key in config_data.keys():
            if key in rendered or key in self.CONFIG_HIDDEN_KEYS or key in leftovers:
                continue
            leftovers.append(key)

        if leftovers:
            title = "⚙️ Advanced"
            body = self._build_config_section(
                title,
                "Background behaviour. Less common values (e.g. commit message presets, "
                "BOM column order) are edited with the [Edit] button.",
            )
            for row, key in enumerate(leftovers):
                self._render_config_field(
                    body, key, config_data[key], row, config_data, display_names, find_targets
                )
            self._config_section_map[title] = leftovers

        # Let the mouse wheel scroll the view from any field (comboboxes keep their own
        # wheel behaviour, which would otherwise change their value).
        self._bind_config_mousewheel(self.config_fields_frame)

    def _on_git_server_type_changed(self, event=None):
        cb = self.config_entries.get("git_server_type")
        ent = self._gitea_url_entry
        if not cb or not ent:
            return
        selected = cb.get()
        if selected == "github":
            ent.config(state="normal")
            ent.delete(0, tk.END)
            ent.insert(0, "https://github.com")
            ent.config(state="disabled", foreground="#9ca3af")
        else:
            ent.config(state="normal", foreground="#1f2937")
            if ent.get() in ("", "https://github.com"):
                ent.delete(0, tk.END)

    def _browse_directory(self, key):
        directory = filedialog.askdirectory(title="Select Directory")
        if directory:
            ent = self.config_entries.get(key)
            if ent:
                ent.delete(0, tk.END)
                ent.insert(0, directory)

    def find_executable(self, key, target_filename):
        btn = self.config_find_btns.get(key)
        cb = self.config_combos.get(key)
        if not btn or not cb:
            return
        
        btn.state(["disabled"])
        btn.config(text="...")
        
        def worker():
            results = []
            search_roots = [
                os.path.expandvars(r"%UserProfile%\scoop"),
                os.path.expandvars(r"%UserProfile%\AppData"),
                r"C:\Program Files\SOLIDWORKS Corp",
            ]
            try:
                for search_root in search_roots:
                    if not os.path.isdir(search_root):
                        continue
                    for root, dirs, files in os.walk(search_root):
                        for f in files:
                            if f.lower() == target_filename.lower():
                                results.append(os.path.join(root, f))
            except Exception:
                pass
            
            def update():
                if cb:
                    current = cb.get()
                    cb['values'] = results
                    if current:
                        cb.set(current)
                    # Re-validate color after find
                    if cb.get() and os.path.exists(cb.get()):
                        cb.configure(foreground="#1f2937")
                    else:
                        cb.configure(foreground="#ef4444")
                if btn:
                    btn.config(text="Find")
                    btn.state(["!disabled"])
                if not results:
                    self.write_log(f"No {target_filename} found in configured search paths.", "warning")
                else:
                    self.write_log(f"Found {len(results)} {target_filename} location(s).", "success")
                self.write_log(f"Find complete for {target_filename}.", "info")
            self.after(0, update)
        
        threading.Thread(target=worker, daemon=True).start()

    @queue_during_bg_tasks
    def save_config_from_view(self):
        config_path = self.config_path
        
        # Read existing config to preserve any other keys
        config_data = {}
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config_data = json.load(f)
            except Exception:
                pass
                
        server_type_ent = self.config_entries.get("git_server_type")
        current_server_type = server_type_ent.get() if server_type_ent else "github"

        for key, ent in self.config_entries.items():
            if key == "gitea_url":
                if current_server_type == "github":
                    config_data[key] = ""
                    continue
                val = ent.get().strip()
                if val == "https://github.com":
                    config_data[key] = ""
                    continue
            else:
                val = ent.get().strip()
            original = config_data.get(key)
            if key in ("llm_verify_ssl", "auto_bg_diff") or isinstance(original, bool):
                config_data[key] = val.lower() in ("true", "1", "yes")
                continue
            if key == "llm_timeout_sec" or (isinstance(original, int) and not isinstance(original, bool)):
                try:
                    config_data[key] = int(val)
                    continue
                except ValueError:
                    pass
            if key == "llm_params" or (isinstance(original, dict) and val.startswith('{')):
                if val.startswith('{'):
                    try:
                        parsed = json.loads(val)
                        if isinstance(parsed, dict):
                            config_data[key] = parsed
                            continue
                    except Exception:
                        try:
                            parsed = ast.literal_eval(val)
                            if isinstance(parsed, dict):
                                config_data[key] = parsed
                                continue
                        except Exception:
                            pass
            if isinstance(original, list) and val.startswith('['):
                try:
                    parsed = ast.literal_eval(val)
                    if isinstance(parsed, list):
                        config_data[key] = parsed
                        continue
                except Exception:
                    pass
            config_data[key] = val
        
        config_data.pop("github_token", None)
            

        try:
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(config_data, f, indent=4, ensure_ascii=False)
                
            # Update app variables that depend on these configs
            if "workspace_path" in config_data:
                ws = config_data["workspace_path"]
                if os.path.isdir(ws):
                    if self.workspace_path != ws:
                        self.workspace_path = ws
                        if hasattr(self, "bg_diff_worker"):
                            self.bg_diff_worker.clear_queue()
                        self.write_log(f"Switched project workspace to: {ws}", "info")
            
            # Re-initialize GitService to apply git_path and git-lfs_path changes immediately
            self.git_service = GitService(self.workspace_path, self.config_path)
                    
            self.write_log("Configuration saved successfully", "success")
            
            # Refresh all views to show the new config
            self.refresh_dashboard()
            self.refresh_file_list()
            self.refresh_history()
            self.trigger_auto_sync_if_enabled()
            
        except Exception as e:
            self.write_log(f"Failed to save configuration: {e}", "error")

    @queue_during_bg_tasks
    def edit_config_file(self):
        config_path = self.config_path
        if not os.path.exists(config_path):
            self.write_log(f"Config file not found: {config_path}", "warning")
            return
        try:
            abs_config_path = os.path.abspath(config_path)
            subprocess.Popen(["notepad.exe", abs_config_path])
            self.write_log(f"Opened {os.path.basename(abs_config_path)} in Notepad.", "info")
        except Exception as e:
            self.write_log(f"Failed to open config file: {e}", "error")

    def edit_llm_prompt_file(self):
        """Open the configured LLM prompt template file in Notepad (auto-creating if missing)."""
        try:
            cfg = self.load_config_data()
            if "llm_prompt_file" in getattr(self, "config_entries", {}):
                ui_val = self.config_entries["llm_prompt_file"].get().strip()
                if ui_val:
                    cfg["llm_prompt_file"] = ui_val
            prompt_path = ensure_prompt_file(cfg)
            subprocess.Popen(["notepad.exe", os.path.abspath(prompt_path)])
            self.write_log(f"Opened LLM prompt template: {prompt_path}", "info")
        except Exception as e:
            self.write_log(f"Failed to open LLM prompt file: {e}", "error")

    def test_llm_connection_from_view(self):
        """Test connectivity to the LLM configured in the Config screen."""
        cfg = self.load_config_data()
        # Pick up unsaved edits from the Config form so users can test before saving
        for key in (
            "llm_provider", "llm_api_style", "llm_base_url", "llm_model",
            "llm_api_key", "llm_timeout_sec", "llm_verify_ssl", "llm_params",
        ):
            ent = getattr(self, "config_entries", {}).get(key)
            if ent is not None:
                val = ent.get().strip()
                if key == "llm_params" and val.startswith("{"):
                    try:
                        cfg[key] = json.loads(val)
                    except Exception:
                        cfg[key] = val
                elif key == "llm_verify_ssl":
                    cfg[key] = val.lower() in ("true", "1", "yes")
                elif key == "llm_timeout_sec":
                    try:
                        cfg[key] = int(val)
                    except Exception:
                        pass
                else:
                    cfg[key] = val

        if hasattr(self, "btn_test_llm"):
            self.btn_test_llm.state(["disabled"])
            self.btn_test_llm.config(text="Testing...")
        self.write_log(
            f"Testing LLM connection: provider={cfg.get('llm_provider')} style={cfg.get('llm_api_style')} model={cfg.get('llm_model')}...",
            "info",
        )

        def _worker():
            ok, msg = test_llm_connection(cfg, extra_env_dirs=[self.workspace_path])

            def _done():
                if hasattr(self, "btn_test_llm"):
                    self.btn_test_llm.config(text="Test LLM")
                    self.btn_test_llm.state(["!disabled"])
                self.write_log(f"[LLM Test] {msg}", "success" if ok else "error")
                if ok:
                    messagebox.showinfo("LLM Connection Test", msg, parent=self)
                else:
                    messagebox.showerror("LLM Connection Test Failed", msg, parent=self)

            self.task_queue.put(('callback', None, _done))

        threading.Thread(target=_worker, daemon=True).start()

    # Markdown extensions used to render the Help documents.
    HELP_MD_EXTENSIONS = ["extra", "codehilite", "toc", "sane_lists", "pymdownx.magiclink", "pymdownx.betterem"]

    def _help_font_stack(self):
        """CSS font stack for the Help view, built from the application's default font.

        Only sans-serif families are listed so the rendered text matches the rest of
        the GUI; Tkhtml has no usable default font of its own and falls back to a
        fixed-width one when a family cannot be resolved.
        """
        try:
            family = str(tkfont.nametofont("TkDefaultFont").actual("family") or "").strip()
        except Exception:
            family = ""

        families = []
        if family:
            families.append("'" + family.replace("'", "").replace('"', "") + "'")
        families.extend(["'Segoe UI'", "'Malgun Gothic'", "'Noto Sans KR'", "Arial", "sans-serif"])
        return ", ".join(families)

    def _render_help_html(self, markdown_body):
        """Convert a Help markdown file into the styled HTML shown in the Help view."""
        html = markdown.markdown(markdown_body, extensions=self.HELP_MD_EXTENSIONS)
        ui_font = self._help_font_stack()
        return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
body {{ font-family: {ui_font}; font-size: 11pt; color: #1f2937; line-height: 1.6; padding: 8px; }}
h1 {{ font-size: 18pt; color: #059669; border-bottom: 2px solid #059669; padding-bottom: 4px; margin-top: 20px; }}
h2 {{ font-size: 14pt; color: #047857; margin-top: 16px; }}
h3 {{ font-size: 12pt; color: #065f46; margin-top: 12px; }}
h4 {{ font-size: 11pt; color: #065f46; }}
code, kbd, samp, tt {{ background: #f3f4f6; padding: 1px 4px; border-radius: 3px; font-size: 10pt; font-family: {ui_font}; }}
pre {{ background: #f3f4f6; padding: 8px; border-radius: 4px; overflow-x: auto; font-family: {ui_font}; }}
pre code {{ background: none; padding: 0; font-family: {ui_font}; }}
blockquote {{ border-left: 4px solid #059669; padding: 4px 12px; margin: 8px 0; color: #4b5563; background: #f0fdfa; }}
table {{ border-collapse: collapse; width: 100%; margin: 8px 0; font-family: {ui_font}; }}
th, td {{ border: 1px solid #d1d5db; padding: 4px 8px; text-align: left; }}
th {{ background: #e5e7eb; font-weight: bold; color: #1f2937; }}
tr:nth-child(even) {{ background: #f9fafb; }}
ul, ol {{ margin: 4px 0; padding-left: 24px; }}
li {{ margin: 2px 0; }}
strong {{ color: #111827; }}
a {{ color: #059669; text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
</style></head><body>{html}</body></html>"""

    def create_help_view(self):
        view = ttk.Frame(self.content_frame)
        
        # Header Row
        header_frm = ttk.Frame(view)
        header_frm.pack(fill="x", padx=16, pady=10)
        lbl_title = ttk.Label(header_frm, text="Help & Documentation", style="Title.TLabel")
        lbl_title.pack(side="left")
        
        script_dir = os.path.dirname(os.path.abspath(__file__))
        help_files = sorted(glob.glob(os.path.join(script_dir, "help_*.md")))
        help_filenames = [os.path.basename(f) for f in help_files]
        if "help_en.md" not in help_filenames:
            help_filenames.append("help_en.md")
        self.help_lang = tk.StringVar(value="help_en.md")
        self.help_cb_lang = ttk.Combobox(header_frm, textvariable=self.help_lang, values=help_filenames, state="readonly", width=15)
        self.help_cb_lang.pack(side="right")
        
        # Card
        card = ttk.Frame(view, style="Card.TFrame")
        card.pack(fill="both", expand=True, padx=16, pady=4)
        
        # Markdown Container
        container = tk.Frame(card, bg="#ffffff", height=380)
        container.pack(fill="both", expand=True, pady=(0, 16))
        container.pack_propagate(False)
        
        md_frame = HtmlFrame(container, messages_enabled=False)
        md_frame.pack(fill="both", expand=True)
        
        def load_help_file(*args):
            file_name = self.help_lang.get()
            file_path = os.path.join(script_dir, file_name)
            body = ""
            if os.path.exists(file_path):
                try:
                    with open(file_path, "r", encoding="utf-8") as f:
                        body = f.read()
                except Exception as e:
                    body = f"Error loading {file_name}:\n{e}"
            else:
                body = f"{file_name} file not found."
            md_frame.load_html(self._render_help_html(body))
        
        self.help_lang.trace_add("write", load_help_file)
        load_help_file()
        
        return view

    def refresh_help_view(self):
        script_dir = os.path.dirname(os.path.abspath(__file__))
        help_files = sorted(glob.glob(os.path.join(script_dir, "help_*.md")))
        help_filenames = [os.path.basename(f) for f in help_files]
        if "help_en.md" not in help_filenames:
            help_filenames.append("help_en.md")
        current = self.help_lang.get()
        self.help_cb_lang.config(values=help_filenames)
        if current not in help_filenames:
            self.help_lang.set("help_en.md")

    def create_about_view(self):
        view = ttk.Frame(self.content_frame)
        
        # Header Row
        header_frm = ttk.Frame(view)
        header_frm.pack(fill="x", padx=16, pady=10)
        lbl_title = ttk.Label(header_frm, text="About GIT4SW", style="Title.TLabel")
        lbl_title.pack(side="left")
        
        # Card
        card = ttk.Frame(view, style="Card.TFrame")
        card.pack(fill="both", expand=True, padx=16, pady=4)
        
        # Text/Instructions Container
        container = tk.Frame(card, bg="#ffffff", height=380)
        container.pack(fill="both", expand=True, padx=16, pady=16)
        container.pack_propagate(False)
        
        txt_about = tk.Text(container, bg="#ffffff", fg="#1f2937", font="TkDefaultFont", wrap="word", relief="flat", height=15)
        
        # Configure hyperlink tags
        txt_about.tag_config("link1", foreground="#2563eb", underline=1)
        txt_about.tag_bind("link1", "<Button-1>", lambda e: webbrowser.open_new("https://codeberg.org/dymaxionkim/GIT4SW"))
        txt_about.tag_bind("link1", "<Enter>", lambda e: txt_about.config(cursor="hand2"))
        txt_about.tag_bind("link1", "<Leave>", lambda e: txt_about.config(cursor=""))

        txt_about.tag_config("link2", foreground="#2563eb", underline=1)
        txt_about.tag_bind("link2", "<Button-1>", lambda e: webbrowser.open_new("https://youtu.be/SGs7_w_s2pI"))
        txt_about.tag_bind("link2", "<Enter>", lambda e: txt_about.config(cursor="hand2"))
        txt_about.tag_bind("link2", "<Leave>", lambda e: txt_about.config(cursor=""))
        
        # Load about text from file
        script_dir = os.path.dirname(os.path.abspath(__file__))
        about_path = os.path.join(script_dir, "about.txt")
        about_text = ""
        if os.path.exists(about_path):
            try:
                with open(about_path, "r", encoding="utf-8") as f:
                    about_text = f.read()
            except Exception as e:
                about_text = f"Error loading about.txt:\n{e}"
        else:
            about_text = "about.txt file not found."
            
        txt_about.insert("1.0", about_text)
        
        # Search for link URLs and apply tags to make them clickable
        links_info = [
            ("https://codeberg.org/dymaxionkim/GIT4SW", "link1"),
            ("https://youtu.be/SGs7_w_s2pI", "link2")
        ]
        for link_url, tag_name in links_info:
            start_idx = "1.0"
            while True:
                pos = txt_about.search(link_url, start_idx, stopindex=tk.END)
                if not pos:
                    break
                end_pos = f"{pos} + {len(link_url)}c"
                txt_about.tag_add(tag_name, pos, end_pos)
                start_idx = end_pos
        txt_about.config(state="disabled")
        
        scrollbar = ttk.Scrollbar(container, orient="vertical", command=txt_about.yview)
        txt_about.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        txt_about.pack(side="left", fill="both", expand=True)
        
        return view

    # ==========================================
    # VIEW 1: DASHBOARD
    # ==========================================
    def create_dashboard_view(self):
        view = ttk.Frame(self.content_frame)
        
        # Top title
        lbl_title = ttk.Label(view, text="Dashboard", style="Title.TLabel")
        lbl_title.pack(anchor="w", padx=16, pady=10)
        
        # Repo Info Card
        repo_card = ttk.Frame(view, style="Card.TFrame")
        repo_card.pack(fill="x", padx=16, pady=4)
        
        lbl_repo_title = ttk.Label(repo_card, text="Repository Configuration", style="CardTitle.TLabel")
        lbl_repo_title.pack(anchor="w", padx=12, pady=(8, 2))
        
        # Local Path Frame with Change button
        local_frm = tk.Frame(repo_card, bg="#ffffff")
        local_frm.pack(fill="x", padx=12, pady=(2, 2))
        
        lbl_local_title = tk.Label(local_frm, text="Local Path:", bg="#ffffff", fg="#1f2937", width=15, anchor="w")
        lbl_local_title.pack(side="left")
        
        self.btn_change_ws = ttk.Button(local_frm, text="Change Workspace", command=self.change_workspace, width=18)
        self.btn_change_ws.pack(side="right", padx=(8, 0))
        
        self.ent_local_dir = ttk.Entry(local_frm)
        self.ent_local_dir.pack(side="left", fill="x", expand=True, padx=(8, 8))
        
        self.lbl_local_status = tk.Label(local_frm, text="", bg="#ffffff", fg="#059669", font=("TkDefaultFont", 9))
        self.lbl_local_status.pack(side="left", padx=(0, 8))
        
        # Remote Server Frame with Clone button
        remote_frm = tk.Frame(repo_card, bg="#ffffff")
        remote_frm.pack(fill="x", padx=12, pady=(2, 2))
        
        lbl_remote_title = tk.Label(remote_frm, text="Remote Server:", bg="#ffffff", fg="#1f2937", width=15, anchor="w")
        lbl_remote_title.pack(side="left")
        
        self.btn_clone = ttk.Button(remote_frm, text="Clone", command=self.clone_repository, width=18)
        self.btn_clone.pack(side="right", padx=(8, 0))
        
        self.ent_remote_url = ttk.Entry(remote_frm)
        self.ent_remote_url.pack(side="left", fill="x", expand=True, padx=(8, 8))
        
        # Branch Selection frame
        branch_frm = tk.Frame(repo_card, bg="#ffffff")
        branch_frm.pack(fill="x", padx=12, pady=(2, 8))
        
        lbl_branch = tk.Label(branch_frm, text="Active Branch:", bg="#ffffff", fg="#1f2937", width=15, anchor="w")
        lbl_branch.pack(side="left", padx=(0, 8))
        
        self.cb_branch = ttk.Combobox(branch_frm, state="readonly", width=30)
        self.cb_branch.pack(side="left", padx=(0, 8))
        self.cb_branch.bind("<<ComboboxSelected>>", self.on_branch_selected)
        
        # [Fix] Set the default style to the dedicated "MakeBranch.TButton" style
        self.btn_make_my_branch = ttk.Button(branch_frm, text="Make my branch", command=self.make_my_branch, style="MakeBranch.TButton")
        self.btn_make_my_branch.pack(side="left")
        
        self.btn_readme = ttk.Button(branch_frm, text="README.md", command=self.open_readme, width=18)
        self.btn_readme.pack(side="right")
        
        # Sync Card
        sync_card = ttk.Frame(view, style="Card.TFrame")
        sync_card.pack(fill="x", padx=16, pady=4)
        
        lbl_sync_title = ttk.Label(sync_card, text="Synchronization", style="CardTitle.TLabel")
        lbl_sync_title.pack(anchor="w", padx=12, pady=(8, 2))
        
        lbl_sync_desc = ttk.Label(sync_card, text="Fetch the latest CAD documents from the remote Git server.", style="Card.TLabel")
        lbl_sync_desc.pack(anchor="w", padx=12, pady=1)
        
        sync_btn_frm = tk.Frame(sync_card, bg="#ffffff")
        sync_btn_frm.pack(fill="x", padx=12, pady=(4, 6))

        self.btn_sync = ttk.Button(sync_btn_frm, text="Get Latest Version (Sync)", style="Primary.TButton", command=self.sync_repository)
        self.btn_sync.pack(side="left", padx=(0, 8))

        self.btn_merge = ttk.Button(sync_btn_frm, text=f"Merge {self.git_service.detect_default_branch()} branch into current branch", style="Primary.TButton", command=self.merge_main_branch)
        self.btn_merge.pack(side="left")
        
        self.chk_auto_sync = tk.Checkbutton(
            sync_btn_frm,
            text="Sync",
            variable=self.auto_sync_var,
            command=self.on_auto_sync_changed,
            bg="#ffffff",
            fg="#1f2937",
            selectcolor="#ffffff",
            activebackground="#ffffff",
            activeforeground="#1f2937",
            highlightbackground="#ffffff",
            highlightcolor="#ffffff",
            font=("TkDefaultFont", 9, "bold"),
            bd=0,
            padx=10
        )
        self.chk_auto_sync.pack(side="left", padx=(12, 0))

        self.chk_auto_backup_conflicts = tk.Checkbutton(
            sync_btn_frm,
            text="Backup",
            variable=self.auto_backup_conflicts_var,
            command=self.on_auto_backup_conflicts_changed,
            bg="#ffffff",
            fg="#1f2937",
            selectcolor="#ffffff",
            activebackground="#ffffff",
            activeforeground="#1f2937",
            highlightbackground="#ffffff",
            highlightcolor="#ffffff",
            font=("TkDefaultFont", 9, "bold"),
            bd=0,
            padx=10
        )
        self.chk_auto_backup_conflicts.pack(side="left", padx=(12, 0))

        self.chk_auto_lock = tk.Checkbutton(
            sync_btn_frm,
            text="Lock",
            variable=self.auto_lock_var,
            command=self.on_auto_lock_changed,
            bg="#ffffff",
            fg="#1f2937",
            selectcolor="#ffffff",
            activebackground="#ffffff",
            activeforeground="#1f2937",
            highlightbackground="#ffffff",
            highlightcolor="#ffffff",
            font=("TkDefaultFont", 9, "bold"),
            bd=0,
            padx=10
        )
        self.chk_auto_lock.pack(side="left", padx=(12, 0))

        self.btn_cleanup_lfs = ttk.Button(sync_btn_frm, text="Cleanup LFS Cache", command=self.show_lfs_cleanup_wizard, width=18)
        self.btn_cleanup_lfs.pack(side="right")

        # SolidWorks templates/library repository (separate Git repository)
        lib_frm = tk.Frame(sync_card, bg="#ffffff")
        lib_frm.pack(fill="x", padx=12, pady=(0, 8))

        self.lbl_sw_library = tk.Label(
            lib_frm,
            text="",
            bg="#ffffff",
            fg="#6b7280",
            anchor="w",
            justify="left",
            wraplength=760,
            # Use the application's default UI font (same as every other label).
            # NOTE: ("TkDefaultFont", 9) would be read as a *family* name and fall
            # back to an unrelated font, so the named font object is used here.
            font=tkfont.nametofont("TkDefaultFont"),
        )
        self.lbl_sw_library.pack(side="left", fill="x", expand=True)

        self.btn_sw_library_sync = ttk.Button(
            lib_frm,
            text="Pull Library",
            command=self.pull_sw_library,
            # Same width as the [Cleanup LFS Cache] button directly above it.
            width=18,
        )
        self.btn_sw_library_sync.pack(side="right", padx=(8, 0))

        # SolidWorks Monitor Card
        sw_card = ttk.Frame(view, style="Card.TFrame")
        sw_card.pack(fill="x", padx=16, pady=4)
        
        lbl_sw_title = ttk.Label(sw_card, text="Live Monitor", style="CardTitle.TLabel")
        lbl_sw_title.pack(anchor="w", padx=12, pady=(8, 2))
        
        # Grid frame for side-by-side layout
        self.sw_status_grid = tk.Frame(sw_card, bg="#ffffff")
        self.sw_status_grid.pack(fill="x", padx=12, pady=(2, 8))
        self.sw_status_grid.columnconfigure(0, weight=1)
        self.sw_status_grid.columnconfigure(1, weight=1)
        
        # Left column labels
        self.lbl_sw_status_active = tk.Label(self.sw_status_grid, text="• SolidWorks Status: Inactive", bg="#ffffff", fg="#1f2937", anchor="w", font="TkDefaultFont")
        self.lbl_sw_status_active.grid(row=0, column=0, sticky="w", pady=0)
        
        self.lbl_sw_status_open = tk.Label(self.sw_status_grid, text="• Open Files: 0", bg="#ffffff", fg="#1f2937", anchor="w", font="TkDefaultFont")
        self.lbl_sw_status_open.grid(row=1, column=0, sticky="w", pady=0)
        
        self.lbl_sw_status_locked = tk.Label(self.sw_status_grid, text="• Locked Files: 0", bg="#ffffff", fg="#1f2937", anchor="w", font="TkDefaultFont")
        self.lbl_sw_status_locked.grid(row=2, column=0, sticky="w", pady=0)
        
        # Right column labels
        self.lbl_sw_status_total = tk.Label(self.sw_status_grid, text="• Total Files: 0", bg="#ffffff", fg="#1f2937", anchor="w", font="TkDefaultFont")
        self.lbl_sw_status_total.grid(row=0, column=1, sticky="w", pady=0)
        
        self.lbl_sw_status_repo_size = tk.Label(self.sw_status_grid, text="• Repository Size: -", bg="#ffffff", fg="#1f2937", anchor="w", font="TkDefaultFont")
        self.lbl_sw_status_repo_size.grid(row=1, column=1, sticky="w", pady=0)
        
        self.lbl_sw_status_repo_start = tk.Label(self.sw_status_grid, text="• Repository Start: -", bg="#ffffff", fg="#1f2937", anchor="w", font="TkDefaultFont")
        self.lbl_sw_status_repo_start.grid(row=2, column=1, sticky="w", pady=0)
        
        return view

    def refresh_dashboard(self):
        self.update_repo_branch_info()
        self.refresh_sw_library_status()
        self.ent_local_dir.delete(0, tk.END)
        self.ent_local_dir.insert(0, os.path.normpath(self.workspace_path))
        # Reset cached first-commit and size info so they're re-fetched for the repository
        self._cached_repo_start = None
        self._cached_repo_size_time = 0.0
        
        # Update button labels to reflect the detected default branch
        default_branch = self.git_service.detect_default_branch()
        if hasattr(self, 'btn_merge'):
            self.btn_merge.config(text=f"Merge {default_branch} branch into current branch")
        if hasattr(self, 'btn_merge_all'):
            self.btn_merge_all.config(text=f"Merge all branches into {default_branch}")
        
        if not self.git_service.is_git_repo():
            self.lbl_local_status.config(text="⚠️ Not a Git Repo", foreground="#ef4444")
            self.btn_sync.state(["disabled"])
            if hasattr(self, 'btn_cleanup_lfs'):
                self.btn_cleanup_lfs.state(["disabled"])
            self.btn_clone.state(["!disabled"])
            self.cb_branch.config(values=[], state="disabled")
            # [Fix] Force-apply dedicated style when disabled
            self.btn_make_my_branch.config(style="MakeBranch.TButton", state="disabled")
        else:
            self.lbl_local_status.config(text="🟢 Git Repo Active", foreground="#10b981")
            url = self.git_service.get_remote_url()
            self.ent_remote_url.delete(0, tk.END)
            if url:
                import re
                clean_url = re.sub(r'^(https?://)[^@/]+@', r'\1', url)
                self.ent_remote_url.insert(0, clean_url)
            self.btn_sync.state(["!disabled"])
            if hasattr(self, 'btn_cleanup_lfs'):
                self.btn_cleanup_lfs.state(["!disabled"])
            self.btn_clone.state(["!disabled"])
            # [Fix] Force-apply dedicated style when disabled
            self.btn_make_my_branch.config(style="MakeBranch.TButton", state="disabled")
            self.load_branches_in_combo()

    def load_branches_in_combo(self):
        if not self.git_service.is_git_repo():
            return
            
        old_branch = self.cb_branch.get()
        
        def run(old_val):
            try:
                branches = self.git_service.get_remote_branches()
                # Remove "HEAD" case-insensitively from branches list
                branches = [b for b in branches if b.upper() != "HEAD"]
                
                # Fetch local branches
                local_branches = self.git_service.get_local_branches()
                for lb in local_branches:
                    if lb.upper() != "HEAD" and lb not in branches:
                        branches.append(lb)
                
                current = self.git_service.get_current_branch()
                
                # If detached HEAD, try to find the corresponding branch
                is_detached = not current or current.upper() == "HEAD" or (self.git_service.repo and self.git_service.repo.head.is_detached)
                if is_detached:
                    try:
                        commit_hash = self.git_service.repo.head.commit.hexsha
                        containing_branches = self.git_service.get_branches_containing_commit(commit_hash)
                        if containing_branches:
                            if old_val in containing_branches:
                                current = old_val
                            else:
                                default = self.git_service.detect_default_branch()
                                if default in containing_branches:
                                    current = default
                                else:
                                    current = sorted(containing_branches)[0]
                        else:
                            current = old_val
                    except Exception:
                        current = old_val
                
                # Make sure the current local branch is in the list (if it's not empty or HEAD)
                if current and current.upper() != "HEAD" and current not in branches:
                    branches.insert(0, current)
                    
                # Get username to determine if "Make my branch" button should be green or gray
                username = getattr(self, 'resolved_username', None)
                if not username:
                    config_path = self.config_path
                    config = {}
                    token = ""
                    if os.path.exists(config_path):
                        try:
                            with open(config_path, "r", encoding="utf-8") as f:
                                config = json.load(f)
                                token = config.get("git_token", "") or config.get("github_token", "")
                        except Exception:
                            pass
                    if token:
                        try:
                            provider = create_provider(config)
                            username = provider.get_username(token)
                        except Exception:
                            pass
                    if not username:
                        try:
                            res = subprocess.run([get_configured_git_exe(), "config", "user.name"], capture_output=True, text=True, check=True)
                            username = res.stdout.strip()
                        except Exception:
                            pass
                    if not username:
                        try:
                            username = os.getlogin()
                        except Exception:
                            pass
                    if username:
                        username = username.strip().replace(" ", "-").lower()
                        self.resolved_username = username
                        if self.git_service:
                            self.git_service.optimize_credential_helper(username)
                
                # Check if username branch exists
                branch_exists = False
                if username:
                    branch_exists = (username in local_branches) or (username in branches)
                
                def update_ui():
                    self.cb_branch.config(values=branches, state="readonly")
                    if current and current.upper() != "HEAD" and current in branches:
                        self.cb_branch.set(current)
                        self.last_active_branch = current
                    else:
                        self.cb_branch.set("")
                        
                    # [Fix] Changed to consistently keep the dedicated style (MakeBranch.TButton) regardless of the button state
                    if username and not branch_exists:
                        self.btn_make_my_branch.config(style="MakeBranch.TButton", state="normal")
                    else:
                        self.btn_make_my_branch.config(style="MakeBranch.TButton", state="disabled")
                        
                    self.update_repo_branch_info()
                        
                self.task_queue.put(('sw_status', None, update_ui))
            except Exception as e:
                print(f"Error loading branches: {e}")
                
        threading.Thread(target=run, args=(old_branch,), daemon=True).start()

    def on_branch_selected(self, event):
        if getattr(self, 'is_switching_branch', False):
            print("DEBUG: Branch switch already in progress. Ignoring event.")
            return
            
        selected_branch = self.cb_branch.get()
        if not selected_branch:
            return
            
        current = self.git_service.get_current_branch()
        if selected_branch == current:
            return
            
        self.is_switching_branch = True
        self.cb_branch.config(state="disabled")
        
        def run(force=False):
            self.increment_tasks()
            print(f"DEBUG: run() thread started with force={force}")
            try:
                self.git_service.switch_branch(selected_branch, force=force)
                
                def on_done():
                    print("DEBUG: on_done() called in GUI thread")
                    self.is_switching_branch = False
                    self.refresh_dashboard()
                    self.refresh_file_list()
                    self.refresh_history()
                    old_display = current if current else "Detached HEAD"
                    self.write_log(f"🔄 BRANCH SWITCHED: [{old_display}] ➡️ [{selected_branch}]", "success")
                    self.trigger_auto_sync_if_enabled()
                    
                self.task_queue.put(('sw_status', None, on_done))
            except Exception as e:
                err_msg = str(e)
                print(f"DEBUG: Exception in run() thread: {err_msg}")
                def on_fail():
                    print(f"DEBUG: on_fail() called in GUI thread with force={force}")
                    self.is_switching_branch = False
                    self.cb_branch.config(state="readonly")
                    self.cb_branch.set(current)
                    
                    err_msg_lower = err_msg.lower()
                    conflict_keywords = ["would be overwritten by checkout", "local changes to the following files", "local changes"]
                    is_conflict = any(kw in err_msg_lower for kw in conflict_keywords)
                    
                    print(f"DEBUG: is_conflict={is_conflict}, not force={not force}")
                    # Intercept local changes conflict error and offer force checkout ONLY if we didn't force it already
                    if not force and is_conflict:
                        ans_force = messagebox.askyesno(
                            "Local Changes Conflict",
                            f"Failed to switch branch due to uncommitted local changes.\n\n"
                            f"Would you like to FORCE switch to '{selected_branch}'?\n"
                            f"⚠️ Warning: This will discard ALL your uncommitted local changes."
                        )
                        if ans_force:
                            self.is_switching_branch = True
                            self.cb_branch.config(state="disabled")
                            threading.Thread(target=run, args=(True,), daemon=True).start()
                        return
                            
                    self.write_log(f"Failed to switch to branch {selected_branch}:\n{err_msg}", "error")
                self.task_queue.put(('sw_status', None, on_fail))
            finally:
                self.decrement_tasks()
                
        threading.Thread(target=run, args=(False,), daemon=True).start()

    @queue_during_bg_tasks
    def make_my_branch(self):
        if getattr(self, 'is_switching_branch', False):
            self.write_log("Operation already in progress.", "warning")
            return
            
        if not self.git_service.is_git_repo():
            self.write_log("Error: Not a Git repository.", "error")
            return
            
        self.is_switching_branch = True
        self.cb_branch.config(state="disabled")
        # [Fix] Apply disabled state along with the dedicated style
        self.btn_make_my_branch.config(style="MakeBranch.TButton", state="disabled")
        
        def run():
            self.increment_tasks()
            try:
                config_path = self.config_path
                config = {}
                token = ""
                if os.path.exists(config_path):
                    try:
                        with open(config_path, "r", encoding="utf-8") as f:
                            config = json.load(f)
                            token = config.get("git_token", "") or config.get("github_token", "")
                    except Exception:
                        pass
                
                provider = create_provider(config) if config else GitHubProvider()
                server_name = provider.get_name().capitalize()
                
                username = None
                if token:
                    try:
                        self.write_log(f"Resolving account name from {server_name}...", "info")
                        username = provider.get_username(token)
                        if username:
                            self.write_log(f"Account name resolved: {username}", "info")
                        else:
                            raise Exception("Empty username response")
                    except Exception as e:
                        self.write_log(f"{server_name} resolution failed: {e}. Trying local Git config...", "warning")
                
                if not username:
                    try:
                        res = subprocess.run([get_configured_git_exe(), "config", "user.name"], capture_output=True, text=True, check=True)
                        username = res.stdout.strip()
                    except Exception:
                        pass
                        
                if not username:
                    try:
                        username = os.getlogin()
                    except Exception:
                        pass
                
                if not username:
                    username = "my-branch"
                
                username = username.strip().replace(" ", "-").lower()
                self.resolved_username = username
                if self.git_service:
                    self.git_service.optimize_credential_helper(username)
                
                repo = self.git_service.repo
                local_branches = self.git_service.get_local_branches()
                remote_branches = self.git_service.get_remote_branches()
                
                branch_exists = (username in local_branches) or (username in remote_branches)
                
                if branch_exists:
                    self.write_log(f"Branch '{username}' already exists. Switching to it...", "info")
                else:
                    self.write_log(f"Branch '{username}' does not exist. Creating new branch...", "info")
                    repo.create_head(username)
                    self.write_log(f"Created new branch '{username}' locally.", "success")
                
                self.git_service.switch_branch(username, force=False)
                
                remote_url = self.git_service.get_remote_url()
                if remote_url and token:
                    try:
                        self.write_log(f"Creating remote branch '{username}' on {server_name}...", "info")
                        head_commit_sha = repo.head.commit.hexsha
                        provider.create_branch(token, remote_url, username, head_commit_sha)
                        self.write_log(f"Successfully created remote branch '{username}'.", "success")
                    except Exception as ge_err:
                        self.write_log(f"Remote branch creation failed: {ge_err}", "warning")
                
                if remote_url:
                    try:
                        self.write_log(f"Configuring local upstream tracking for '{username}'...", "info")
                        self.git_service._run_lfs_cmd(["git", "push", "-u", "origin", username])
                        self.write_log(f"Upstream tracking configured for branch '{username}'.", "success")
                    except Exception as pe:
                        self.write_log(f"Failed to configure upstream: {pe}", "warning")
                
                def on_done():
                    self.is_switching_branch = False
                    self.cb_branch.config(state="readonly")
                    self.refresh_dashboard()
                    self.refresh_file_list()
                    self.refresh_history()
                    self.write_log(f"🔄 Checked out branch '{username}' successfully.", "success")
                    
                self.task_queue.put(('sw_status', None, on_done))
                
            except Exception as e:
                err_msg = str(e)
                def on_fail():
                    self.is_switching_branch = False
                    self.cb_branch.config(state="readonly")
                    self.refresh_dashboard()
                    self.write_log(f"Failed to make/switch branch: {err_msg}", "error")
                self.task_queue.put(('sw_status', None, on_fail))
            finally:
                self.decrement_tasks()
                
        threading.Thread(target=run, daemon=True).start()

    # ==========================================
    # VIEW 2: FILE MANAGER
    # ==========================================
    def create_file_manager_view(self):
        view = ttk.Frame(self.content_frame)
        
        # Main Panel (File Table + Actions)
        main_panel = ttk.Frame(view)
        main_panel.pack(fill="both", expand=True, padx=16, pady=10)
        
        # Header Row
        header_frm = ttk.Frame(main_panel)
        header_frm.pack(fill="x", pady=(0, 6))
        self.btn_refresh = ttk.Button(header_frm, text="Refresh", command=self.refresh_file_list)
        self.btn_refresh.pack(side="right")
        self.btn_find_top = ttk.Button(header_frm, text="Find Top", style="Primary.TButton", command=self.find_top_assemblies)
        self.btn_find_top.pack(side="right", padx=(0, 8))
        btn_open = ttk.Button(header_frm, text="Open", command=self.open_workspace_in_explorer)
        btn_open.pack(side="right", padx=(0, 8))
        
        # Path filter combobox (placed to the left of "Open" button)
        self.cb_path_filter = ttk.Combobox(header_frm, state="readonly", width=55)
        self.cb_path_filter.pack(side="right", padx=(0, 8))
        self.cb_path_filter.config(values=["All Files"])
        self.cb_path_filter.set("All Files")
        self.cb_path_filter.bind("<<ComboboxSelected>>", self.on_path_filter_selected)
        
        # Sort order combobox (placed to the left of path filter)
        self.cb_sort_order = ttk.Combobox(header_frm, state="readonly", width=20, values=["by Name", "by Extension", "by Status", "by Solidworks", "by Locked"])
        self.cb_sort_order.pack(side="right", padx=(0, 8))
        self.cb_sort_order.set("by Name")
        self.cb_sort_order.bind("<<ComboboxSelected>>", self.on_sort_order_selected)
        
        # Table Scroll Frame
        table_frm = ttk.Frame(main_panel)
        table_frm.pack(fill="both", expand=True)
        
        # Multi selection checklist treeview (Custom color-coded table)
        self.tree = CustomFileTable(table_frm)
        self.tree.pack(fill="both", expand=True)
        
        # Actions Toolbar
        actions_frm = ttk.Frame(main_panel)
        actions_frm.pack(fill="x", pady=6)
        
        self.btn_lock = ttk.Button(actions_frm, text="Lock", style="Primary.TButton", width=6, command=self.lock_file)
        self.btn_lock.pack(side="left", padx=4)
        
        self.btn_unlock = ttk.Button(actions_frm, text="Unlock", width=8, command=self.unlock_file)
        self.btn_unlock.pack(side="left", padx=4)
        
        self.btn_force_unlock = ttk.Button(actions_frm, text="Force Unlock", style="Danger.TButton", width=12, command=self.force_unlock_file)
        self.btn_force_unlock.pack(side="left", padx=4)
        
        self.btn_discard = ttk.Button(actions_frm, text="Discard", style="Danger.TButton", width=8, command=self.discard_changes)
        self.btn_discard.pack(side="left", padx=4)
        
        self.btn_edrawings = ttk.Button(actions_frm, text="eDrawings", style="Primary.TButton", width=9, command=self.open_external_viewer)
        self.btn_edrawings.pack(side="left", padx=4)
        
        self.btn_solidworks = ttk.Button(actions_frm, text="Solidworks", style="Primary.TButton", width=10, command=self.open_solidworks)
        self.btn_solidworks.pack(side="left", padx=4)
        
        self.btn_orphan = ttk.Button(actions_frm, text="Orphan", style="Danger.TButton", width=8, command=self.open_orphan_dialog)
        self.btn_orphan.pack(side="left", padx=4)

        self.btn_export = ttk.Button(actions_frm, text="EXPORT", style="BOM.TButton", width=8, command=self.open_export_dialog)
        self.btn_export.pack(side="left", padx=4)
        
        self.btn_bom = ttk.Button(actions_frm, text="BOM", style="BOM.TButton", width=5, command=self.generate_bom_action)
        self.btn_bom.state(["disabled"])
        self.btn_bom.pack(side="left", padx=4)
        
        self.btn_diff = ttk.Button(actions_frm, text="Diff", style="Diff.TButton", width=5, command=self.show_diff_popup)
        self.btn_diff.state(["disabled"])
        self.btn_diff.pack(side="left", padx=4)
        
        self.lbl_selected_count = ttk.Label(actions_frm, text="Selected: 0", style="TLabel")
        self.lbl_selected_count.pack(side="right", padx=8)
        
        # Bind tree selection event to update selected file count
        def update_selected_count(event=None):
            count = len(self.tree.selection())
            self.lbl_selected_count.config(text=f"Selected: {count}")
            self.on_file_selected_change()
            
        self.tree.treeview.bind("<<TreeviewSelect>>", update_selected_count)
        
        # Save Version Card (Commit form)
        save_card = ttk.Frame(main_panel, style="Card.TFrame")
        save_card.pack(fill="x", pady=(6, 0))

        save_hdr_frm = tk.Frame(save_card, bg="#ffffff")
        save_hdr_frm.pack(fill="x", padx=8, pady=(4, 2))

        lbl_save_title = ttk.Label(save_hdr_frm, text="Save Version & Upload (Check-in) — 1-line Summary", style="CardTitle.TLabel")
        lbl_save_title.pack(side="left")

        self.lbl_ai_diff_status = ttk.Label(save_hdr_frm, text="", foreground="#6b7280", background="#ffffff", font=("TkDefaultFont", 8))
        self.lbl_ai_diff_status.pack(side="right")
        
        self.txt_message = tk.Text(save_card, height=2, bg="#ffffff", fg="#1f2937", insertbackground="#000000", relief="solid", bd=1, highlightthickness=0, font="TkDefaultFont")
        self.txt_message.pack(fill="x", padx=8, pady=2)
        
        btn_save_frm = ttk.Frame(save_card, style="TFrame")
        btn_save_frm.pack(fill="x", padx=8, pady=(2, 6))
        
        # Pack buttons first on the right side
        self.btn_save_all = ttk.Button(btn_save_frm, text="Upload Every Files Version", style="Primary.TButton", command=self.save_all_versions)
        self.btn_save_all.pack(side="right")
        
        self.btn_save_ver = ttk.Button(btn_save_frm, text="Upload Selected File Version", command=self.save_version)
        self.btn_save_ver.pack(side="right", padx=(0, 8))

        self.btn_commit_desc = ttk.Button(btn_save_frm, text="Description", command=self.open_commit_description_editor)
        self.btn_commit_desc.pack(side="right", padx=(0, 8))

        self.btn_ai_draft = ttk.Button(btn_save_frm, text="AI Draft", command=self.generate_ai_commit_message)
        self.btn_ai_draft.pack(side="right", padx=(0, 8))
        
        # Commit message selection combobox (stretched to the left end)
        self.cb_commit_msg = ttk.Combobox(btn_save_frm, state="readonly", postcommand=self.load_commit_messages)
        self.cb_commit_msg.set("")
        self.cb_commit_msg.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.cb_commit_msg.bind("<<ComboboxSelected>>", self.on_commit_msg_selected)
        
        # Load predefined commit messages from config.json
        self.load_commit_messages()
        
        return view

    def _on_bg_diff_status_changed(self, ready, total, is_indexing):
        """Update compact AI diff cache status pill on UI thread."""
        def _update():
            if not hasattr(self, "lbl_ai_diff_status"):
                return
            if total <= 0:
                self.lbl_ai_diff_status.config(text="")
            elif is_indexing:
                self.lbl_ai_diff_status.config(
                    text=f"AI Diff: analyzing ({ready}/{total})...",
                    foreground="#2563eb",
                )
            elif ready >= total:
                self.lbl_ai_diff_status.config(
                    text=f"AI Diff Ready ({ready}/{total})",
                    foreground="#059669",
                )
            else:
                self.lbl_ai_diff_status.config(
                    text=f"AI Diff Cached ({ready}/{total})",
                    foreground="#6b7280",
                )
        try:
            self.task_queue.put(('callback', None, _update))
        except Exception:
            pass

    def _update_desc_button_label(self):
        if not hasattr(self, "btn_commit_desc"):
            return
        body = (getattr(self, "commit_description_body", "") or "").strip()
        if body:
            line_cnt = sum(1 for ln in body.splitlines() if ln.strip())
            self.btn_commit_desc.config(text=f"Description ({line_cnt})")
        else:
            self.btn_commit_desc.config(text="Description")

    def open_commit_description_editor(self):
        """Open modal dialog to edit the detailed bullet description for the pending commit."""
        summary = self.txt_message.get("1.0", tk.END).strip().splitlines()
        summary_line = summary[0].strip() if summary else ""
        dlg = CommitDescriptionDialog(
            self,
            summary_text=summary_line,
            description_text=getattr(self, "commit_description_body", ""),
            readonly=False,
        )
        self.wait_window(dlg)
        if dlg.result is not None:
            self.commit_description_body = dlg.result
            self._update_desc_button_label()

    def _build_full_commit_message(self):
        """Combine 1-line summary (txt_message) with detailed bullet description."""
        raw_summary = self.txt_message.get("1.0", tk.END).strip()
        if not raw_summary:
            return ""
        # Keep the check-in box clean as a single-line summary if newlines were pasted
        summary_lines = [ln.strip() for ln in raw_summary.splitlines() if ln.strip()]
        summary = summary_lines[0] if summary_lines else ""
        extra_from_box = "\n".join(summary_lines[1:]).strip() if len(summary_lines) > 1 else ""

        body_parts = []
        if extra_from_box:
            body_parts.append(extra_from_box)
        desc = (getattr(self, "commit_description_body", "") or "").strip()
        if desc:
            body_parts.append(desc)

        if body_parts:
            return f"{summary}\n\n" + "\n".join(body_parts)
        return summary

    def _collect_ai_target_entries(self):
        """Determine target changed files for AI commit message generation.
        If changed files are selected in the File Manager table, target those;
        otherwise target all changed files in the workspace.
        """
        status_by_lower = {}
        for f in (getattr(self, "files_data", None) or []):
            status_by_lower[f["file"].replace("\\", "/").lower()] = f

        selected_items = self.tree.selection() if hasattr(self, "tree") else ()
        selected_changed = []
        for item in selected_items:
            vals = self.tree.item(item, "values")
            if not vals:
                continue
            rel = vals[0].replace("\\", "/")
            info = status_by_lower.get(rel.lower())
            if info and info.get("status") in ("modified", "untracked", "deleted"):
                selected_changed.append({"file": info["file"], "status": info["status"]})

        if selected_changed:
            return selected_changed

        # Fallback: all changed files from git status --porcelain (covers Upload Every Files Version)
        all_entries = []
        try:
            status_out = self.git_service._run_lfs_cmd(["git", "-c", "core.quotepath=false", "status", "--porcelain", "-u"])
            for line in status_out.splitlines():
                if len(line) < 3:
                    continue
                code = line[:2]
                fp = line[3:].strip().replace("\\", "/")
                if (code.startswith("R") or code.startswith("C")) and " -> " in fp:
                    fp = fp.split(" -> ", 1)[1].strip()
                if "\t" in fp:
                    fp = fp.split("\t")[0].replace("\\", "/")
                if fp.startswith('"') and fp.endswith('"'):
                    fp = fp[1:-1]
                    try:
                        import codecs
                        b, _ = codecs.escape_decode(bytes(fp, "utf-8"))
                        fp = b.decode("utf-8").replace("\\", "/")
                    except Exception:
                        pass
                if "?" in code or code.startswith("A"):
                    st = "untracked"
                elif "D" in code:
                    st = "deleted"
                else:
                    st = "modified"
                all_entries.append({"file": fp, "status": st})
        except Exception:
            for f in (getattr(self, "files_data", None) or []):
                if f.get("status") in ("modified", "untracked", "deleted"):
                    all_entries.append({"file": f["file"], "status": f["status"]})
        return all_entries

    @queue_during_bg_tasks
    def generate_ai_commit_message(self):
        """Generate 1-line summary (txt_message) + file-by-file bullets ([Description]) via LLM."""
        if not self.git_service.is_git_repo():
            self.write_log("Not a valid Git repository.", "warning")
            return

        cfg = self.load_config_data()
        if str(cfg.get("llm_api_style", "openai")).strip().lower() == "disabled":
            self.write_log("LLM commit message generation is disabled in Config.", "warning")
            return

        selected_prefix = self.cb_commit_msg.get().strip() if hasattr(self, "cb_commit_msg") else ""
        # Preserve trailing space from preset list if present (e.g. "상세설계 : ")
        raw_preset_selected = self.cb_commit_msg.get() if hasattr(self, "cb_commit_msg") else ""
        presets = [v for v in (self.cb_commit_msg["values"] if hasattr(self, "cb_commit_msg") else []) if str(v).strip()]

        raw_hint = self.txt_message.get("1.0", tk.END).strip()
        if raw_preset_selected and raw_hint.startswith(raw_preset_selected.strip()):
            user_hint = raw_hint[len(raw_preset_selected.strip()):].strip()
        else:
            user_hint = raw_hint

        self.btn_ai_draft.state(["disabled"])
        self.btn_ai_draft.config(text="Generating...")
        self.write_log("Preparing SolidWorks change summary for AI commit message...", "info")

        def _worker():
            self.increment_tasks()
            try:
                target_entries = self._collect_ai_target_entries()
                if not target_entries:
                    self.task_queue.put(('warning', "No modified, new, or deleted files found to summarize.", None))
                    return

                def _progress(msg):
                    self.write_log(f"[AI Draft] {msg}", "info")

                diffs = self.bg_diff_worker.prepare_diffs_for_commit(target_entries, progress_cb=_progress)
                payload = build_llm_payload(diffs)

                provider_name = cfg.get("llm_provider", "strata")
                model_name = cfg.get("llm_model", "")
                self.write_log(
                    f"[AI Draft] Calling LLM ({provider_name} / {model_name}) for {len(diffs)} file(s)...",
                    "info",
                )

                summary, description = generate_commit_message(
                    diff_payload=payload,
                    config=cfg,
                    commit_presets=presets,
                    selected_prefix=raw_preset_selected if selected_prefix else "",
                    user_hint=user_hint,
                    extra_env_dirs=[self.workspace_path],
                )

                def _apply_result():
                    self.txt_message.delete("1.0", tk.END)
                    self.txt_message.insert("1.0", summary)
                    self.commit_description_body = description
                    self._update_desc_button_label()
                    self.write_log(
                        f"AI commit message drafted ({len(diffs)} file(s)). Click [Description] to review/edit detailed bullets.",
                        "success",
                    )

                self.task_queue.put(('callback', None, _apply_result))
            except Exception as e:
                self.task_queue.put(('error', f"AI Draft failed:\n{e}", None))
            finally:
                def _restore_btn():
                    if hasattr(self, "btn_ai_draft"):
                        self.btn_ai_draft.config(text="AI Draft")
                        self.btn_ai_draft.state(["!disabled"])
                self.task_queue.put(('callback', None, _restore_btn))
                self.decrement_tasks()

        threading.Thread(target=_worker, daemon=True).start()

    @staticmethod
    def _sync_disk_lock_permissions(workspace_path, remote_locks):
        """Sync read-only flags on disk to match remote LFS lock ownership."""
        import stat
        cleared_count = 0
        marked_ro_count = 0
        for rel_path, lock_info in (remote_locks or {}).items():
            abs_path = os.path.abspath(os.path.join(workspace_path, rel_path))
            if os.path.exists(abs_path):
                try:
                    mode = os.stat(abs_path).st_mode
                    if lock_info.get('is_ours'):
                        if not (mode & stat.S_IWRITE):
                            os.chmod(abs_path, mode | stat.S_IWRITE)
                            cleared_count += 1
                    else:
                        if (mode & stat.S_IWRITE):
                            os.chmod(abs_path, mode & ~stat.S_IWRITE)
                            marked_ro_count += 1
                except Exception as ce:
                    print(f"Failed to adjust attribute on '{abs_path}': {ce}")
        return cleared_count, marked_ro_count

    def _apply_locks_to_files_data(self, remote_locks):
        """Update cached files_data lock columns in-place without re-running git status."""
        if not getattr(self, 'files_data', None):
            return
        locks_lower = {k.lower().replace("\\", "/"): v for k, v in (remote_locks or {}).items()}
        changed = False
        for f in self.files_data:
            f_path_lower = f['file'].lower().replace("\\", "/")
            if f_path_lower in locks_lower:
                new_locked = True
                new_by = locks_lower[f_path_lower]['owner']
                new_ours = locks_lower[f_path_lower]['is_ours']
            else:
                new_locked = False
                new_by = None
                new_ours = False
            if (
                f.get('locked') != new_locked
                or f.get('locked_by') != new_by
                or f.get('is_our_lock') != new_ours
            ):
                f['locked'] = new_locked
                f['locked_by'] = new_by
                f['is_our_lock'] = new_ours
                changed = True
        if changed:
            self.populate_file_table()

    @queue_during_bg_tasks
    def refresh_file_list(self, preloaded_locks=None):
        if getattr(self, 'is_refreshing_file_list', False):
            return
            
        if not self.git_service.is_git_repo():
            children = self.tree.get_children()
            if children:
                self.tree.treeview.delete(*children)
            return

        self.is_refreshing_file_list = True

        # Carry over previous lock info to prevent visual flickering
        old_locks = {}
        if getattr(self, 'files_data', None):
            for f in self.files_data:
                old_locks[f['file'].lower().replace("\\", "/")] = {
                    'locked': f.get('locked', False),
                    'locked_by': f.get('locked_by', None),
                    'is_our_lock': f.get('is_our_lock', False)
                }

        def run():
            try:
                if preloaded_locks is not None:
                    files_data = self.git_service.get_status(locks=preloaded_locks)
                    cleared_count, marked_ro_count = self._sync_disk_lock_permissions(
                        self.workspace_path, preloaded_locks
                    )
                else:
                    # 1. Fetch file list locally using locks={} to avoid network calls
                    files_data = self.git_service.get_status(locks={})
                    for f in files_data:
                        f_path_lower = f['file'].lower().replace("\\", "/")
                        if f_path_lower in old_locks:
                            f['locked'] = old_locks[f_path_lower]['locked']
                            f['locked_by'] = old_locks[f_path_lower]['locked_by']
                            f['is_our_lock'] = old_locks[f_path_lower]['is_our_lock']
                    cleared_count, marked_ro_count = 0, 0
                
                def update_gui():
                    self.files_data = files_data
                    
                    # Extract unique directories (displayed with \ separator)
                    dirs = set()
                    for file_info in files_data:
                        d = os.path.dirname(file_info['file']) or "."
                        d = d.replace("/", "\\")
                        dirs.add(d)
                        
                    sorted_dirs = ["All Files"] + sorted(list(dirs))
                    current_filter = self.cb_path_filter.get()
                    self.cb_path_filter.config(values=sorted_dirs)
                    if current_filter not in sorted_dirs:
                        self.cb_path_filter.set("All Files")
                    else:
                        self.cb_path_filter.set(current_filter)
                        
                    self.populate_file_table()
                    if hasattr(self, "bg_diff_worker"):
                        self.bg_diff_worker.schedule_files(files_data)
                    if preloaded_locks is not None and (cleared_count > 0 or marked_ro_count > 0):
                        self.write_log(
                            f"Synced local file permissions: Cleared read-only on {cleared_count} files (locked by you), "
                            f"marked {marked_ro_count} files as read-only (locked by others).",
                            "success"
                        )
                            
                self.task_queue.put(('callback', None, update_gui))
                
                # 2. Trigger asynchronous background remote lock fetch only if locks weren't preloaded
                if preloaded_locks is None:
                    def fetch_remote_locks():
                        try:
                            remote_locks = self.git_service.get_lfs_locks()
                            c_cnt, m_cnt = self._sync_disk_lock_permissions(
                                self.workspace_path, remote_locks
                            )
                            
                            def update_locks_gui():
                                self._apply_locks_to_files_data(remote_locks)
                                if c_cnt > 0 or m_cnt > 0:
                                    self.write_log(
                                        f"Synced local file permissions: Cleared read-only on {c_cnt} files (locked by you), "
                                        f"marked {m_cnt} files as read-only (locked by others).",
                                        "success"
                                    )
                                
                            self.task_queue.put(('callback', None, update_locks_gui))
                        except Exception as le:
                            print(f"Background locks fetch failed: {le}")
                    
                    threading.Thread(target=fetch_remote_locks, daemon=True).start()
                
            except Exception as e:
                def on_error():
                    self.write_log(f"Failed to load file list: {e}", "error")
                self.task_queue.put(('callback', None, on_error))
            finally:
                self.is_refreshing_file_list = False

        threading.Thread(target=run, daemon=True).start()

    def on_path_filter_selected(self, event):
        self.populate_file_table()

    def on_sort_order_selected(self, event):
        self.populate_file_table()

    def load_commit_messages(self):
        commit_messages = [""]
        config_data = self.load_config_data()
        cm = config_data.get("commit_messages", [])
        if isinstance(cm, list) and cm:
            commit_messages.extend(str(item) for item in cm)
        else:
            commit_messages.extend([
                "Conceptual Design: ",
                "Detailed Design: ",
                "Design Review: ",
                "Drawing Creation: ",
                "Prototype Manufacturing: ",
                "Prototype Revision: ",
                "Testing & Evaluation: ",
                "Production Transfer: "
            ])
            
        if hasattr(self, 'cb_commit_msg'):
            self.cb_commit_msg['values'] = commit_messages
            current = self.cb_commit_msg.get()
            if current not in commit_messages:
                self.cb_commit_msg.set("")

    def on_commit_msg_selected(self, event):
        selected = self.cb_commit_msg.get()
        self.txt_message.delete("1.0", tk.END)
        self.txt_message.insert("1.0", selected)

    def populate_file_table(self):
        # Save selection (convert tree display value (\) to internal format (/) for storage)
        selected_paths = []
        for item in self.tree.selection():
            values = self.tree.item(item, 'values')
            if values:
                selected_paths.append(values[0].replace("\\", "/"))
        selected_set = set(selected_paths)
        open_lower_set = {f.lower() for f in self.last_open_files}
                
        # Clear list in one batch
        children = self.tree.get_children()
        if children:
            self.tree.treeview.delete(*children)
            
        if not getattr(self, 'files_data', None):
            return

        selected_path = self.cb_path_filter.get()
        if not selected_path:
            selected_path = "All Files"
        # Convert combobox display value (\) to internal format (/)
        selected_path_norm = selected_path.replace("\\", "/") if selected_path != "All Files" else "All Files"
        
        # 1. Filter files_data
        filtered_files = []
        for file_info in self.files_data:
            dir_name = os.path.dirname(file_info['file']) or "."
            if selected_path_norm == "All Files" or dir_name == selected_path_norm:
                filtered_files.append(file_info)

        # 2. Sort filtered_files
        sort_method = self.cb_sort_order.get()
        if sort_method == "by Extension":
            filtered_files.sort(key=lambda f: (os.path.splitext(f['file'])[1].lower(), f['file'].lower()))
        elif sort_method == "by Status":
            status_weights = {
                'untracked': 0,   # "New File"
                'modified': 1,    # "Modified"
                'deleted': 1.5,   # "Deleted"
                'unmodified': 2   # "Unmodified"
            }
            filtered_files.sort(key=lambda f: (status_weights.get(f['status'], 9), f['file'].lower()))
        elif sort_method == "by Solidworks":
            filtered_files.sort(key=lambda f: (0 if f['file'].lower() in open_lower_set else 1, f['file'].lower()))
        elif sort_method == "by Locked":
            def get_locked_owner(f):
                val = f.get('locked_by') if f.get('locked') else "—"
                return val if val else "—"
            filtered_files.sort(key=lambda f: (get_locked_owner(f).lower(), f['file'].lower()))
        else:  # "by Name"
            filtered_files.sort(key=lambda f: (os.path.basename(f['file']).lower(), f['file'].lower()))
            
        # 3. Populate tree
        status_map = {
            'modified': '🟢 Modified',
            'untracked': '🔵 New File',
            'deleted': '🔴 Deleted',
            'unmodified': '⚪ Unmodified'
        }
        for file_info in filtered_files:
            status_text = status_map.get(file_info['status'], file_info['status'])
            is_open_in_sw = "🟢 Open" if file_info['file'].lower() in open_lower_set else "—"
            owner_text = file_info['locked_by'] if file_info['locked'] else "—"
            
            # Display file path with \ separator
            display_path = file_info['file'].replace("/", "\\")
            
            new_item = self.tree.insert("", "end", values=(
                display_path,
                status_text,
                is_open_in_sw,
                owner_text
            ))
            
            if file_info['file'] in selected_set:
                self.tree.selection_add(new_item)
 
        # Update the selected count label
        if hasattr(self, 'lbl_selected_count'):
            count = len(self.tree.selection())
            self.lbl_selected_count.config(text=f"Selected: {count}")
 
        # Enable/disable buttons based on file list status
        self.update_button_states_by_file_list()
 
    def update_button_states_by_file_list(self):
        """Enable/disable buttons based on the Locked/Status column states in the table.
        Not called while background tasks are running or when not in a Git repository."""
        if getattr(self, 'bg_tasks_count', 0) > 0:
            return
        if not self.git_service.is_git_repo():
            return
 
        # Determine state by reading directly from table columns
        # Column order: 0=File Path, 1=Status, 2=SolidWorks, 3=Locked
        has_locked = False
        has_unlocked = False
        has_modified = False
        has_new = False
        has_deleted = False
 
        for item in self.tree.get_children():
            values = self.tree.item(item, 'values')
            if not values:
                continue
 
            # Locked column (index 3): "—" or empty means Unlocked; a value means Locked
            locked_val = values[3] if len(values) > 3 else ""
            if locked_val and str(locked_val).strip() not in ("", "—", "-"):
                has_locked = True
            else:
                has_unlocked = True
 
            # Status column (index 1): "Modified", "New File" or "Deleted"
            status_val = values[1] if len(values) > 1 else ""
            if status_val and "Modified" in str(status_val):
                has_modified = True
            if status_val and "New File" in str(status_val):
                has_new = True
            if status_val and "Deleted" in str(status_val):
                has_deleted = True
 
        # Unlock / Force Unlock: enabled only when there are Locked files
        if has_locked:
            self.btn_unlock.state(["!disabled"])
            self.btn_force_unlock.state(["!disabled"])
        else:
            self.btn_unlock.state(["disabled"])
            self.btn_force_unlock.state(["disabled"])
 
        # Lock: enabled only when there are Unlocked files
        if has_unlocked:
            self.btn_lock.state(["!disabled"])
        else:
            self.btn_lock.state(["disabled"])
 
        # Discard: enabled only when there are Modified files
        if has_modified:
            self.btn_discard.state(["!disabled"])
        else:
            self.btn_discard.state(["disabled"])
 
        # Upload Selected / Upload Every: enabled when there are Modified, New or Deleted files
        if has_modified or has_new or has_deleted:
            self.btn_save_ver.state(["!disabled"])
            self.btn_save_all.state(["!disabled"])
        else:
            self.btn_save_ver.state(["disabled"])
            self.btn_save_all.state(["disabled"])

    # ==========================================
    # Orphan file cleanup
    # ==========================================
    @queue_during_bg_tasks
    def open_orphan_dialog(self):
        """Opens the Orphan Files dialog for the files currently shown in the table.

        Orphan = a .sldprt that no .sldasm inside the current path filter references.
        Drawings that only reference orphan parts are listed alongside them.
        """
        if not self.git_service.is_git_repo():
            self.write_log("Not a Git repository.", "warning")
            return

        existing = getattr(self, "_orphan_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_force()
                    return
            except Exception:
                pass

        scope_label = self.cb_path_filter.get() or "All Files"
        parts, assemblies, drawings = [], [], []
        for item in self.tree.get_children():
            values = self.tree.item(item, 'values')
            if not values:
                continue
            rel_path = values[0].replace("\\", "/")
            lower = rel_path.lower()
            if lower.endswith(".sldprt"):
                parts.append(rel_path)
            elif lower.endswith(".sldasm"):
                assemblies.append(rel_path)
            elif lower.endswith(".slddrw"):
                drawings.append(rel_path)

        if not parts:
            self.write_log(
                f"No .sldprt files in the current list to check for orphans "
                f"(scope: '{scope_label}').", "warning")
            return

        self._orphan_dialog = OrphanFilesDialog(
            self, self.git_service, self.workspace_path,
            parts, assemblies, drawings, scope_label,
        )



    # Pre-check for SolidWorks files open/unsaved state
    def check_sw_open_state(self, file_rel_path):
        """
        Prompts user if file is open in SolidWorks.
        Called from background/worker threads.
        Uses cached `self.last_open_files` to check open status without calling COM.
        If the file is open, COM close is run in the worker thread.
        Any UI messagebox prompting is dispatched safely to the GUI thread.
        """
        # 1. Quick check using cached open files (runs instantly on worker thread)
        is_open = any(f.lower() == file_rel_path.lower() for f in self.last_open_files)
        if not is_open:
            return True # Not open, safe to proceed
            
        # 2. It is open. We need to query/close via COM in the background thread,
        # but the dialog must be shown on the GUI thread.
        def thread_safe_prompt(title, is_dirty):
            res_q = queue.Queue()
            
            def show_msgbox():
                dirty_msg = "\n⚠️ Warning: There are unsaved changes in SolidWorks." if is_dirty else ""
                msg = f"File '{title}' is open in SolidWorks.{dirty_msg}\n\nDo you want to Save & Close it before performing the Git operation?"
                ans = messagebox.askyesnocancel("SolidWorks File Active", msg)
                if ans is True: # Yes
                    res = 'save_and_close'
                elif ans is False: # No
                    ans2 = messagebox.askyesno("Confirm Close", "Close without saving? (Unsaved changes will be lost.)")
                    res = 'close_only' if ans2 else 'ignore'
                else: # Cancel
                    res = 'cancel'
                res_q.put(res)
                
            self.task_queue.put(('callback', None, show_msgbox))
            return res_q.get() # blocks background thread until GUI thread sets result
            
        return self.sw_service.check_and_close_file(file_rel_path, self.workspace_path, thread_safe_prompt)

    @queue_during_bg_tasks
    def lock_file(self):
        selected_items = self.tree.selection()
        if not selected_items:
            self.write_log("Select at least one file to lock.", "warning")
            return
            
        files_to_lock = [self.tree.item(item, 'values')[0].replace("\\", "/") for item in selected_items]
        
        # Disable buttons on GUI thread
        self.btn_lock.config(text="Locking...")
        self.btn_lock.state(["disabled"])
        
        def run():
            self.increment_tasks()
            try:
                # Run check_sw_open_state in worker thread
                for file_rel_path in files_to_lock:
                    if not self.check_sw_open_state(file_rel_path):
                        return
                        
                success_count = 0
                errors = []
                results = self.git_service.batch_lock_files(files_to_lock, max_workers=10)
                for file_rel_path, success, message in results:
                    if success:
                        # Force clear read-only attribute on disk immediately after locking
                        abs_path = os.path.abspath(os.path.join(self.workspace_path, file_rel_path))
                        if os.path.exists(abs_path):
                            import stat
                            try:
                                mode = os.stat(abs_path).st_mode
                                os.chmod(abs_path, mode | stat.S_IWRITE)
                            except Exception as chmod_e:
                                print(f"Failed to clear read-only on locked file '{abs_path}': {chmod_e}")
                        success_count += 1
                        # Track as manually locked so the periodic monitor does NOT
                        # auto-unlock it when the file is closed in SolidWorks.
                        self.files_manually_locked_by_us.add(file_rel_path.lower().replace("\\", "/"))
                    else:
                        errors.append(f"Failed to lock {file_rel_path}: {message}")
                
                if errors:
                    err_msg = "\n".join(errors)
                    self.task_queue.put(('error', f"Locked {success_count} files, but errors occurred:\n\n{err_msg}", None))
                else:
                    self.task_queue.put(('success', f"Locked {success_count} files successfully!", None))
            finally:
                self.decrement_tasks()
                
            import time
            time.sleep(0.75)
            self.task_queue.put(('callback', None, self.refresh_file_list))
                
        threading.Thread(target=run, daemon=True).start()

    @queue_during_bg_tasks
    def unlock_file(self):
        selected_items = self.tree.selection()
        if not selected_items:
            self.write_log("Select at least one file to unlock.", "warning")
            return
            
        files_to_unlock = [self.tree.item(item, 'values')[0].replace("\\", "/") for item in selected_items]
        
        # Disable buttons on GUI thread
        self.btn_unlock.state(["disabled"])
        
        def run():
            self.increment_tasks()
            try:
                # Run check_sw_open_state in worker thread
                for file_rel_path in files_to_unlock:
                    if not self.check_sw_open_state(file_rel_path):
                        return
                        
                success_count = 0
                errors = []
                files_to_unlock_batch = []
                for file_rel_path in files_to_unlock:
                    # Check if file is locked by someone else
                    rel_path_lower = file_rel_path.lower().replace("\\", "/")
                    locked_by_others = False
                    if getattr(self, 'files_data', None):
                        for f in self.files_data:
                            if f['file'].lower().replace("\\", "/") == rel_path_lower:
                                if f.get('locked', False) and not f.get('is_our_lock', False):
                                    locked_by_others = True
                                break
                    if locked_by_others:
                        errors.append(f"Failed to unlock {file_rel_path}: Lock is held by another user.")
                        continue
                    files_to_unlock_batch.append(file_rel_path)

                if files_to_unlock_batch:
                    results = self.git_service.batch_unlock_files(files_to_unlock_batch, max_workers=10)
                    for file_rel_path, success, message in results:
                        if success:
                            # Re-enable read-only attribute on disk immediately after unlocking
                            abs_path = os.path.abspath(os.path.join(self.workspace_path, file_rel_path))
                            if os.path.exists(abs_path):
                                import stat
                                try:
                                    mode = os.stat(abs_path).st_mode
                                    os.chmod(abs_path, mode & ~stat.S_IWRITE)
                                except Exception as chmod_e:
                                    print(f"Failed to set read-only on unlocked file '{abs_path}': {chmod_e}")
                            success_count += 1
                            # Clean up our tracking sets
                            rel_path_lower = file_rel_path.lower().replace("\\", "/")
                            matched_path = None
                            for f in self.files_locked_by_us:
                                if f.lower() == rel_path_lower:
                                    matched_path = f
                                    break
                            if matched_path:
                                self.files_locked_by_us.remove(matched_path)
                            # Remove from manual lock tracking set as well
                            for f in self.files_manually_locked_by_us:
                                if f.lower() == rel_path_lower:
                                    self.files_manually_locked_by_us.discard(f)
                                    break
                        else:
                            errors.append(f"Failed to unlock {file_rel_path}: {message}")
                
                if errors:
                    err_msg = "\n".join(errors)
                    self.task_queue.put(('error', f"Unlocked {success_count} files, but errors occurred:\n\n{err_msg}", None))
                else:
                    self.task_queue.put(('success', f"Unlocked {success_count} files successfully!", None))
            finally:
                self.decrement_tasks()
                
            import time
            time.sleep(0.75)
            self.task_queue.put(('callback', None, self.refresh_file_list))
                
        threading.Thread(target=run, daemon=True).start()

    @queue_during_bg_tasks
    def force_unlock_file(self):
        selected_items = self.tree.selection()
        if not selected_items:
            self.write_log("Select at least one file to force unlock.", "warning")
            return
            
        files_to_unlock = [self.tree.item(item, 'values')[0].replace("\\", "/") for item in selected_items]
        
        ans = messagebox.askyesno(
            "Confirm Force Unlock", 
            f"Are you sure you want to FORCE unlock the selected {len(files_to_unlock)} files?\n"
            "This might overwrite another user's modifications."
        )
        if not ans:
            return
            
        self.btn_force_unlock.state(["disabled"])
        
        def run():
            self.increment_tasks()
            try:
                # Run check_sw_open_state in worker thread
                for file_rel_path in files_to_unlock:
                    if not self.check_sw_open_state(file_rel_path):
                        return
                        
                success_count = 0
                errors = []
                results = self.git_service.batch_unlock_files(files_to_unlock, max_workers=10, force=True)
                for file_rel_path, success, message in results:
                    if success:
                        # Re-enable read-only attribute on disk immediately after force unlocking
                        abs_path = os.path.abspath(os.path.join(self.workspace_path, file_rel_path))
                        if os.path.exists(abs_path):
                            import stat
                            try:
                                mode = os.stat(abs_path).st_mode
                                os.chmod(abs_path, mode & ~stat.S_IWRITE)
                            except Exception as chmod_e:
                                print(f"Failed to set read-only on force unlocked file '{abs_path}': {chmod_e}")
                        success_count += 1
                        # Clean up both tracking sets
                        rel_path_lower = file_rel_path.lower().replace("\\", "/")
                        matched_path = None
                        for f in self.files_locked_by_us:
                            if f.lower() == rel_path_lower:
                                matched_path = f
                                break
                        if matched_path:
                            self.files_locked_by_us.remove(matched_path)
                        for f in self.files_manually_locked_by_us:
                            if f.lower() == rel_path_lower:
                                self.files_manually_locked_by_us.discard(f)
                                break
                    else:
                        errors.append(f"Failed to force unlock {file_rel_path}: {message}")
                
                if errors:
                    err_msg = "\n".join(errors)
                    self.task_queue.put(('error', f"Force unlocked {success_count} files, but errors occurred:\n\n{err_msg}", None))
                else:
                    self.task_queue.put(('success', f"Force unlocked {success_count} files successfully!", None))
            finally:
                self.decrement_tasks()
                
            import time
            time.sleep(0.75)
            self.task_queue.put(('callback', None, self.refresh_file_list))
                
        threading.Thread(target=run, daemon=True).start()

    @queue_during_bg_tasks
    def save_version(self):
        selected_items = self.tree.selection()
        if not selected_items:
            self.write_log("Select at least one file to upload/commit.", "warning")
            return
            
        files_to_save = [self.tree.item(item, 'values')[0].replace("\\", "/") for item in selected_items]
        msg = self._build_full_commit_message()
        if not msg:
            self.write_log("Please write a description of the version changes.", "warning")
            return
            
        self.btn_save_ver.config(text="Uploading...")
        self.btn_save_ver.state(["disabled"])
        
        def run():
            self.increment_tasks()
            success = False
            try:
                # 1. Check open in SolidWorks
                try:
                    open_docs = self.sw_service.get_all_open_documents()
                except Exception:
                    open_docs = []
                
                repo_path_norm = os.path.abspath(self.workspace_path).replace("\\", "/")
                current_open_files = set()
                for doc in open_docs:
                    filepath = doc['path']
                    if filepath:
                        filepath_norm = os.path.abspath(filepath).replace("\\", "/")
                        if filepath_norm.lower().startswith(repo_path_norm.lower()):
                            rel_path = filepath_norm[len(repo_path_norm):].strip("/")
                            if rel_path:
                                corrected_path = self.git_service.get_correct_filepath_casing(rel_path)
                                current_open_files.add(corrected_path.lower())
                                
                open_targets = [f for f in files_to_save if f.lower() in current_open_files]
                if open_targets:
                    res_q = queue.Queue()
                    def show_sw_warning():
                        messagebox.showwarning(
                            "Warning",
                            "Warning: One or more target files are currently open in Solidworks. Upload cannot proceed."
                        )
                        res_q.put(True)
                    self.task_queue.put(('callback', None, show_sw_warning))
                    res_q.get()
                    return
                
                # 2. Check locks
                locks = self.git_service.get_lfs_locks()
                locks_lower = {k.lower(): v for k, v in locks.items()}
                
                locked_by_others = []
                for fp in files_to_save:
                    if fp.lower() in locks_lower:
                        if not locks_lower[fp.lower()]['is_ours']:
                            locked_by_others.append(fp)
                            
                files_to_commit = list(files_to_save)
                if locked_by_others:
                    res_q = queue.Queue()
                    def show_lock_warning():
                        ans = messagebox.askyesno(
                            "Warning",
                            "Warning: One or more target files are currently Locked by another account. Proceed excluding these files?"
                        )
                        res_q.put(ans)
                    self.task_queue.put(('callback', None, show_lock_warning))
                    proceed = res_q.get()
                    if not proceed:
                        return
                    else:
                        files_to_commit = [f for f in files_to_save if f not in locked_by_others]
                        if not files_to_commit:
                            res_q2 = queue.Queue()
                            def show_empty_warning():
                                messagebox.showinfo("No Files to Upload", "All target files were excluded. Upload cancelled.")
                                res_q2.put(True)
                            self.task_queue.put(('callback', None, show_empty_warning))
                            res_q2.get()
                            return
                
                import git
                # 1. Stage selected files (.backup scratch files are always excluded,
                #    and any already-tracked .backup entries are dropped from the index).
                rel_paths = []
                for fp in files_to_commit:
                    rel_path = self.git_service.get_correct_filepath_casing(fp)
                    rel_paths.append(rel_path)
                
                try:
                    self.git_service.stage_for_commit(rel_paths, log=self.write_log)
                except Exception as e:
                    raise RuntimeError(f"Failed to stage/remove files in index: {e}")
                
                orig_head = self.git_service.get_branch_tip_commit("HEAD") or "HEAD~1"

                # Commit locally first
                name = "SolidWorks Designer"
                email = "designer@example.com"
                try:
                    reader = self.git_service.repo.config_reader()
                    name = reader.get_value("user", "name", default="SolidWorks Designer")
                    email = reader.get_value("user", "email", default="designer@example.com")
                except Exception:
                    pass
                author = git.Actor(name, email)
                
                try:
                    import git.exc
                    try:
                        self.git_service.repo.index.commit(msg, author=author, committer=author)
                        self.write_log("Saved changes locally.", "success")
                    except git.exc.HookExecutionError as e:
                        if "post-commit" in str(e):
                            self.write_log("Saved changes locally (post-commit hook failed/ignored).", "warning")
                        else:
                            raise
                except Exception as e:
                    raise RuntimeError(f"Local commit failed: {e}")
                
                # 2. Pull & Conflict Resolution (if remote is configured)
                remote_url = self.git_service.get_remote_url()
                branch = self.git_service.get_current_branch()
                
                if remote_url and branch:
                    self.write_log("Fetching remote tracking branch...", "info")
                    try:
                        self.git_service._run_lfs_cmd(["git", "fetch", "origin"])
                        
                        conflicted_files = self.git_service.check_merge_conflicts(f"origin/{branch}")
                        if conflicted_files:
                            self.write_log(f"Conflicts pre-detected in {len(conflicted_files)} files! Showing resolution dialog...", "warning")
                            resolutions = self.prompt_multi_conflict_resolution(
                                conflicted_files,
                                is_pull=True
                            )
                            if resolutions is None:
                                self.write_log("Upload cancelled by user. Rolling back local commit...", "warning")
                                self.git_service._run_lfs_cmd(["git", "reset", "--soft", orig_head])
                                return
                            
                            self.write_log("Applying resolutions and completing sync...", "info")
                            self.git_service.sync_pull_with_resolutions(resolutions)
                        else:
                            self.write_log("No conflicts detected. Performing standard pull...", "info")
                            try:
                                self.git_service.sync_pull_clean()
                            except MergeConflictError as mce:
                                self.write_log("Merge conflict occurred during pull. Showing resolution dialog...", "warning")
                                resolutions = self.prompt_multi_conflict_resolution(
                                    mce.conflicted_files,
                                    is_pull=True
                                )
                                if resolutions is None:
                                    self.write_log("Upload cancelled by user. Aborting merge and rolling back local commit...", "warning")
                                    self.git_service.abort_merge()
                                    self.git_service._run_lfs_cmd(["git", "reset", "--soft", orig_head])
                                    return
                                
                                self.write_log("Applying resolutions to complete sync...", "info")
                                self.git_service.resolve_conflicts_and_commit(f"origin/{branch}", resolutions)
                            
                        # 3. Push to remote
                        self.write_log("Pushing committed changes to remote server...", "info")
                        self.git_service._run_lfs_cmd(["git", "push", "origin", branch])
                    except Exception as sync_err:
                        # If fetch/pull/push failed, rollback local commit too
                        self.write_log(f"Upload sync failed: {sync_err}. Rolling back local commit...", "error")
                        self.git_service.abort_merge()
                        self.git_service._run_lfs_cmd(["git", "reset", "--soft", orig_head])
                        raise sync_err
                        
                # 4. Try to automatically unlock if they were ours (fetch locks once and batch unlock)
                try:
                    locks = self.git_service.get_lfs_locks()
                    locks_by_lower = {l_path.lower(): (l_path, info) for l_path, info in locks.items()}
                    to_unlock = []
                    for file_rel_path in files_to_commit:
                        match = locks_by_lower.get(file_rel_path.lower())
                        if match and match[1].get('is_ours'):
                            to_unlock.append(match[0])
                    if to_unlock:
                        unlock_results = self.git_service.batch_unlock_files(to_unlock, max_workers=5)
                        for u_path, u_ok, _ in unlock_results:
                            if u_ok:
                                rel_path_lower = u_path.lower().replace("\\", "/")
                                for f in list(self.files_locked_by_us):
                                    if f.lower() == rel_path_lower:
                                        self.files_locked_by_us.discard(f)
                                        break
                                for f in list(self.files_manually_locked_by_us):
                                    if f.lower() == rel_path_lower:
                                        self.files_manually_locked_by_us.discard(f)
                                        break
                                abs_u = os.path.join(self.workspace_path, u_path)
                                if os.path.exists(abs_u):
                                    try:
                                        mode = os.stat(abs_u).st_mode
                                        os.chmod(abs_u, mode & ~stat.S_IWRITE)
                                    except Exception:
                                        pass
                except Exception:
                    pass
                        
                def on_done():
                    self.txt_message.delete("1.0", tk.END)
                    self.cb_commit_msg.set("")
                    self.commit_description_body = ""
                    self._update_desc_button_label()
                    
                self.task_queue.put(('success', f"Version saved and uploaded to server successfully for {len(files_to_commit)} files!", on_done))
                success = True
            except Exception as e:
                self.task_queue.put(('error', f"Upload failed:\n{e}", None))
            finally:
                self.decrement_tasks()
                
            if success:
                import time
                time.sleep(0.75)
                self.task_queue.put(('callback', None, self.refresh_file_list))
                
        threading.Thread(target=run, daemon=True).start()

    @queue_during_bg_tasks
    def save_all_versions(self):
        msg = self._build_full_commit_message()
        if not msg:
            self.write_log("Please write a description of the version changes.", "warning")
            return
            
        self.btn_save_ver.state(["disabled"])
        self.btn_save_all.config(text="Uploading All...")
        self.btn_save_all.state(["disabled"])
        
        def run():
            self.increment_tasks()
            try:
                # Get all changed files in the repo
                try:
                    all_changed = []
                    status_out = self.git_service._run_lfs_cmd(["git", "-c", "core.quotepath=false", "status", "--porcelain", "-u"])
                    for line in status_out.splitlines():
                        if len(line) >= 3:
                            status_code = line[:2]
                            filepath = line[3:].strip().replace("\\", "/")
                            if (status_code.startswith("R") or status_code.startswith("C")) and " -> " in filepath:
                                filepath = filepath.split(" -> ", 1)[1].strip()
                            if "\t" in filepath:
                                filepath = filepath.split("\t")[0].replace("\\", "/")
                            if filepath.startswith('"') and filepath.endswith('"'):
                                filepath = filepath[1:-1]
                                try:
                                    import codecs
                                    b, _ = codecs.escape_decode(bytes(filepath, "utf-8"))
                                    filepath = b.decode("utf-8").replace("\\", "/")
                                except Exception:
                                    pass
                            all_changed.append(filepath)
                except Exception as e:
                    self.task_queue.put(('error', f"Failed to get repository status: {e}", None))
                    return

                # .backup/ is app-internal scratch space; never stage it.
                backup_changed = [f for f in all_changed if is_backup_path(f)]
                if backup_changed:
                    all_changed = [f for f in all_changed if not is_backup_path(f)]
                    self.write_log(
                        f"Excluded {len(backup_changed)} app-internal .backup file(s) from the upload.",
                        "info",
                    )
                
                if not all_changed:
                    res_q = queue.Queue()
                    def show_no_changes():
                        messagebox.showinfo("No Changes", "No changes detected to upload.")
                        res_q.put(True)
                    self.task_queue.put(('callback', None, show_no_changes))
                    res_q.get()
                    return
                
                target_sw_files = [f for f in all_changed if os.path.splitext(f)[1].lower() in ('.sldprt', '.sldasm', '.slddrw')]
                
                # 1. Check open in SolidWorks
                try:
                    open_docs = self.sw_service.get_all_open_documents()
                except Exception:
                    open_docs = []
                
                repo_path_norm = os.path.abspath(self.workspace_path).replace("\\", "/")
                current_open_files = set()
                for doc in open_docs:
                    filepath = doc['path']
                    if filepath:
                        filepath_norm = os.path.abspath(filepath).replace("\\", "/")
                        if filepath_norm.lower().startswith(repo_path_norm.lower()):
                            rel_path = filepath_norm[len(repo_path_norm):].strip("/")
                            if rel_path:
                                corrected_path = self.git_service.get_correct_filepath_casing(rel_path)
                                current_open_files.add(corrected_path.lower())
                                
                open_targets = [f for f in target_sw_files if f.lower() in current_open_files]
                if open_targets:
                    res_q = queue.Queue()
                    def show_sw_warning():
                        messagebox.showwarning(
                            "Warning",
                            "Warning: One or more target files are currently open in Solidworks. Upload cannot proceed."
                        )
                        res_q.put(True)
                    self.task_queue.put(('callback', None, show_sw_warning))
                    res_q.get()
                    return
                
                # 2. Check locks
                locks = self.git_service.get_lfs_locks()
                locks_lower = {k.lower(): v for k, v in locks.items()}
                
                locked_by_others = []
                for fp in target_sw_files:
                    if fp.lower() in locks_lower:
                        if not locks_lower[fp.lower()]['is_ours']:
                            locked_by_others.append(fp)
                            
                files_to_stage = list(all_changed)
                if locked_by_others:
                    res_q = queue.Queue()
                    def show_lock_warning():
                        ans = messagebox.askyesno(
                            "Warning",
                            "Warning: One or more target files are currently Locked by another account. Proceed excluding these files?"
                        )
                        res_q.put(ans)
                    self.task_queue.put(('callback', None, show_lock_warning))
                    proceed = res_q.get()
                    if not proceed:
                        return
                    else:
                        files_to_stage = [f for f in all_changed if f not in locked_by_others]
                        if not files_to_stage:
                            res_q2 = queue.Queue()
                            def show_empty_warning():
                                messagebox.showinfo("No Files to Upload", "All target files were excluded. Upload cancelled.")
                                res_q2.put(True)
                            self.task_queue.put(('callback', None, show_empty_warning))
                            res_q2.get()
                            return
                
                import git
                if not self.git_service.is_git_repo():
                    raise RuntimeError("Not a git repository.")
                repo = self.git_service.repo
                
                # 1. Stage the files (.backup scratch files are always excluded)
                self.write_log("Staging changes via Git CLI...", "info")
                self.git_service.stage_for_commit(files_to_stage, log=self.write_log)
                
                orig_head = self.git_service.get_branch_tip_commit("HEAD") or "HEAD~1"

                # Get signature details from repo config or default
                name = "SolidWorks Designer"
                email = "designer@example.com"
                try:
                    reader = repo.config_reader()
                    name = reader.get_value("user", "name", default="SolidWorks Designer")
                    email = reader.get_value("user", "email", default="designer@example.com")
                except Exception:
                    pass
                author = git.Actor(name, email)
                
                # 2. Commit locally first
                self.write_log("Creating commit via GitPython...", "info")
                try:
                    import git.exc
                    try:
                        commit = repo.index.commit(msg, author=author, committer=author)
                        self.write_log(f"Created commit locally: {commit.hexsha[:7]}", "success")
                    except git.exc.HookExecutionError as e:
                        if "post-commit" in str(e):
                            commit = repo.head.commit
                            self.write_log(f"Created commit locally: {commit.hexsha[:7]} (post-commit hook failed/ignored)", "warning")
                        else:
                            raise
                except Exception as e:
                    raise RuntimeError(f"Local commit failed: {e}")
                
                # 3. Pull & Conflict Resolution (if remote configured)
                remote_url = self.git_service.get_remote_url()
                branch = self.git_service.get_current_branch()
                
                if remote_url and branch:
                    self.write_log("Fetching remote tracking branch...", "info")
                    try:
                        self.git_service._run_lfs_cmd(["git", "fetch", "origin"])
                        
                        conflicted_files = self.git_service.check_merge_conflicts(f"origin/{branch}")
                        if conflicted_files:
                            self.write_log(f"Conflicts pre-detected in {len(conflicted_files)} files! Showing resolution dialog...", "warning")
                            resolutions = self.prompt_multi_conflict_resolution(
                                conflicted_files,
                                is_pull=True
                            )
                            if resolutions is None:
                                self.write_log("Upload cancelled by user. Rolling back local commit...", "warning")
                                self.git_service._run_lfs_cmd(["git", "reset", "--soft", orig_head])
                                return
                            
                            self.write_log("Applying resolutions and completing sync...", "info")
                            self.git_service.sync_pull_with_resolutions(resolutions)
                        else:
                            self.write_log("No conflicts detected. Performing standard pull...", "info")
                            try:
                                self.git_service.sync_pull_clean()
                            except MergeConflictError as mce:
                                self.write_log("Merge conflict occurred during pull. Showing resolution dialog...", "warning")
                                resolutions = self.prompt_multi_conflict_resolution(
                                    mce.conflicted_files,
                                    is_pull=True
                                )
                                if resolutions is None:
                                    self.write_log("Upload cancelled by user. Aborting merge and rolling back local commit...", "warning")
                                    self.git_service.abort_merge()
                                    self.git_service._run_lfs_cmd(["git", "reset", "--soft", orig_head])
                                    return
                                
                                self.write_log("Applying resolutions to complete sync...", "info")
                                self.git_service.resolve_conflicts_and_commit(f"origin/{branch}", resolutions)
                            
                        # 4. Push to remote
                        self.write_log("Pushing committed changes to remote server...", "info")
                        self.git_service._run_lfs_cmd(["git", "push", "-u", "origin", branch])
                        self.write_log(f"Successfully pushed branch '{branch}' to remote server.", "success")
                    except Exception as sync_err:
                        self.write_log(f"Upload sync failed: {sync_err}. Rolling back local commit...", "error")
                        self.git_service.abort_merge()
                        self.git_service._run_lfs_cmd(["git", "reset", "--soft", orig_head])
                        raise sync_err
                
                # Try to automatically unlock if they were ours (fetch locks once and batch unlock)
                sw_committed = [f for f in files_to_stage if os.path.splitext(f)[1].lower() in ('.sldprt', '.sldasm', '.slddrw')]
                if sw_committed:
                    try:
                        locks = self.git_service.get_lfs_locks()
                        locks_by_lower = {l_path.lower(): (l_path, info) for l_path, info in locks.items()}
                        to_unlock = []
                        for file_rel_path in sw_committed:
                            match = locks_by_lower.get(file_rel_path.lower())
                            if match and match[1].get('is_ours'):
                                to_unlock.append(match[0])
                        if to_unlock:
                            unlock_results = self.git_service.batch_unlock_files(to_unlock, max_workers=5)
                            for u_path, u_ok, _ in unlock_results:
                                if u_ok:
                                    rel_path_lower = u_path.lower().replace("\\", "/")
                                    for f in list(self.files_locked_by_us):
                                        if f.lower() == rel_path_lower:
                                            self.files_locked_by_us.discard(f)
                                            break
                                    for f in list(self.files_manually_locked_by_us):
                                        if f.lower() == rel_path_lower:
                                            self.files_manually_locked_by_us.discard(f)
                                            break
                                    abs_u = os.path.join(self.workspace_path, u_path)
                                    if os.path.exists(abs_u):
                                        try:
                                            mode = os.stat(abs_u).st_mode
                                            os.chmod(abs_u, mode & ~stat.S_IWRITE)
                                        except Exception:
                                            pass
                    except Exception:
                        pass
                
                def on_done():
                    self.txt_message.delete("1.0", tk.END)
                    self.cb_commit_msg.set("")
                    self.commit_description_body = ""
                    self._update_desc_button_label()
                    self.refresh_file_list()
                    self.refresh_history()
                    self.load_branches_in_combo()
                    
                self.task_queue.put(('success', "Successfully saved all versions and uploaded to remote server!", on_done))
            except Exception as e:
                self.task_queue.put(('error', f"Upload all failed:\n{e}", None))
            finally:
                self.decrement_tasks()
                
        threading.Thread(target=run, daemon=True).start()

    # ==========================================
    # VIEW 3: HISTORY LOG
    # ==========================================
    def create_history_view(self):
        view = ttk.Frame(self.content_frame)
        
        # Header Row
        header_frm = ttk.Frame(view)
        header_frm.pack(fill="x", padx=16, pady=10)
        lbl_hist_title = ttk.Label(header_frm, text="Version History Log", style="Title.TLabel")
        lbl_hist_title.pack(side="left")
        btn_refresh = ttk.Button(header_frm, text="Refresh History", command=self.refresh_history)
        btn_refresh.pack(side="right")
        
        # Table
        table_frm = ttk.Frame(view)
        table_frm.pack(fill="both", expand=True, padx=16, pady=4)
        
        self.hist_tree = ttk.Treeview(table_frm, columns=("hash", "designer", "date", "desc"), show="headings", selectmode="browse")
        self.hist_tree.heading("hash", text="Version ID")
        self.hist_tree.heading("designer", text="Designer")
        self.hist_tree.heading("date", text="Date")
        self.hist_tree.heading("desc", text="Description")
        
        self.hist_tree.column("hash", width=100, anchor="center")
        self.hist_tree.column("designer", width=120, anchor="center")
        self.hist_tree.column("date", width=130, anchor="center")
        self.hist_tree.column("desc", width=400, anchor="w")
        
        # Bold tag for current checkout commit — inherit system default font, apply bold
        default_font = tkfont.nametofont("TkDefaultFont")
        bold_font = default_font.copy()
        bold_font.configure(weight="bold")
        self.hist_tree.tag_configure("current_commit", font=bold_font, foreground="#059669")
        self.hist_tree.bind("<Double-1>", self.on_history_double_click)
        self.hist_tree.bind("<<TreeviewSelect>>", self.on_history_select)
        
        vsb = ttk.Scrollbar(table_frm, orient="vertical", command=self.hist_tree.yview)
        self.hist_tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.hist_tree.pack(side="left", fill="both", expand=True)
        
        # Actions Row
        actions_frm = ttk.Frame(view)
        actions_frm.pack(fill="x", padx=16, pady=10)
        
        self.btn_restore = ttk.Button(actions_frm, text="Restore Selected Version", style="Primary.TButton", command=self.restore_version)
        self.btn_restore.pack(side="left", padx=4)
        
        self.btn_restore_latest = ttk.Button(actions_frm, text="Return to Latest Version", command=self.restore_latest)
        self.btn_restore_latest.pack(side="left", padx=4)

        self.btn_hist_desc = ttk.Button(actions_frm, text="Description", command=self.show_selected_history_description)
        self.btn_hist_desc.state(["disabled"])
        self.btn_hist_desc.pack(side="left", padx=4)
        
        self.btn_graph = ttk.Button(actions_frm, text="Graph", command=self.show_git_graph)
        self.btn_graph.pack(side="right", padx=4)
        
        self.btn_browse_graph = ttk.Button(actions_frm, text="Browse Graph", command=self.browse_git_graph)
        self.btn_browse_graph.pack(side="right", padx=4)
        
        return view

    def create_maintainer_view(self):
        view = ttk.Frame(self.content_frame)
        
        # Header Row
        header_frm = ttk.Frame(view)
        header_frm.pack(fill="x", padx=16, pady=10)
        lbl_title = ttk.Label(header_frm, text="Maintainer Operations", style="Title.TLabel")
        lbl_title.pack(side="left")
        
        # Make New Repository Card
        card = ttk.Frame(view, style="Card.TFrame")
        card.pack(fill="x", padx=16, pady=4)
        
        lbl_card_title = ttk.Label(card, text="Make New Repository", style="CardTitle.TLabel")
        lbl_card_title.pack(anchor="w", padx=12, pady=(8, 2))
        
        input_frm = tk.Frame(card, bg="#ffffff")
        input_frm.pack(fill="x", padx=12, pady=(2, 8))
        
        lbl_repo = ttk.Label(input_frm, text="New Repository Name:", style="Card.TLabel")
        lbl_repo.pack(side="left")
        
        self.ent_new_repo_name = ttk.Entry(input_frm)
        self.ent_new_repo_name.pack(side="left", fill="x", expand=True, padx=(8, 8))
        
        btn_make = ttk.Button(input_frm, text="Make", command=self.on_make_repo_clicked)
        btn_make.pack(side="right")
        
        # Maintain Card
        maintain_card = ttk.Frame(view, style="Card.TFrame")
        maintain_card.pack(fill="x", padx=16, pady=4)
        
        lbl_maintain_title = ttk.Label(maintain_card, text="Maintain", style="CardTitle.TLabel")
        lbl_maintain_title.pack(anchor="w", padx=12, pady=(8, 2))
        
        maintain_frm = tk.Frame(maintain_card, bg="#ffffff")
        maintain_frm.pack(fill="x", padx=12, pady=(2, 8))
        
        self.btn_merge_all = ttk.Button(maintain_frm, text=f"Merge all branches into {self.git_service.detect_default_branch()}", style="Primary.TButton", command=self.on_merge_all_branches_clicked)
        self.btn_merge_all.pack(side="left")
        
        return view

    def _copy_template_dir(self, src, dest):
        import shutil
        if os.path.isdir(src):
            if not os.path.exists(dest):
                os.makedirs(dest)
            for item in os.listdir(src):
                s = os.path.join(src, item)
                d_name = ("." + item[1:]) if item.startswith("_") else item
                d = os.path.join(dest, d_name)
                self._copy_template_dir(s, d)
        else:
            shutil.copy2(src, dest)

    def backup_conflicted_files(self, conflicted_files, theirs_ref=None):
        """Backup both ours/theirs versions of conflicted files to .backup/ directory.

        Saves git stage 2 (ours) and stage 3 (theirs) to _OURS, _THEIRS suffix files.
        When no stages exist because the merge hasn't started yet, falls back to the
        committed versions from HEAD (ours) and theirs_ref (theirs).
        """
        import shutil
        import subprocess as _sp

        # workspace_path is taken from the app window (self), not from GitService.
        # GitService only has repo_path; without workspace_path the backup path cannot be found.
        workspace_path = getattr(self, 'workspace_path', None)
        if not workspace_path:
            # Fallback: use git_service.repo_path
            workspace_path = getattr(self.git_service, 'repo_path', None)
        if not workspace_path:
            self.write_log("⚠️ Cannot backup: workspace path is unknown.", "warning")
            return

        backup_root = os.path.join(workspace_path, ".backup")
        try:
            os.makedirs(backup_root, exist_ok=True)
        except Exception as e:
            self.write_log(f"⚠️ Failed to create backup directory: {e}", "warning")
            return

        # Git executable path
        git_exe = getattr(self.git_service, 'git_path', None) or "git"

        def _git_show(ref, git_rel, cwd):
            """Run git show <ref>:<git_rel> and return data with LFS smudge applied."""
            res = _sp.run(
                [git_exe, "show", f"{ref}:{git_rel}"],
                stdout=_sp.PIPE, stderr=_sp.PIPE,
                cwd=cwd
            )
            if res.returncode != 0 or not res.stdout:
                return None
            data = res.stdout
            if data.startswith(b"version https://git-lfs"):
                smudge = _sp.run(
                    [git_exe, "lfs", "smudge"],
                    input=data, stdout=_sp.PIPE, stderr=_sp.PIPE,
                    cwd=cwd
                )
                if smudge.returncode == 0:
                    data = smudge.stdout
            return data

        for f_rel in conflicted_files:
            src_path = os.path.normpath(os.path.join(workspace_path, f_rel))
            git_rel = f_rel.replace("\\", "/")
            base_name, ext = os.path.splitext(os.path.basename(f_rel))

            # 1) Backup OURS version
            ours_backup = os.path.join(backup_root, f"{base_name}_OURS{ext}")
            try:
                if os.path.exists(ours_backup):
                    try:
                        os.chmod(ours_backup, os.stat(ours_backup).st_mode | stat.S_IWRITE)
                    except Exception:
                        pass
                data = _git_show(":2", git_rel, workspace_path) or _git_show("HEAD", git_rel, workspace_path)
                if data:
                    with open(ours_backup, "wb") as fh:
                        fh.write(data)
                    self.write_log(f"💾 Backup OURS:   {f_rel} -> .backup/{os.path.basename(ours_backup)}", "info")
                else:
                    if os.path.exists(src_path):
                        shutil.copy2(src_path, ours_backup)
                        self.write_log(f"💾 Backup OURS (worktree): {f_rel} -> .backup/{os.path.basename(ours_backup)}", "info")
            except Exception as e_ours:
                self.write_log(f"⚠️ Failed to backup OURS for {f_rel}: {e_ours}", "warning")

            # 2) Backup THEIRS version
            theirs_backup = os.path.join(backup_root, f"{base_name}_THEIRS{ext}")
            try:
                if os.path.exists(theirs_backup):
                    try:
                        os.chmod(theirs_backup, os.stat(theirs_backup).st_mode | stat.S_IWRITE)
                    except Exception:
                        pass
                data = _git_show(":3", git_rel, workspace_path)
                if not data and theirs_ref:
                    data = _git_show(theirs_ref, git_rel, workspace_path)
                if data:
                    with open(theirs_backup, "wb") as fh:
                        fh.write(data)
                    self.write_log(f"💾 Backup THEIRS: {f_rel} -> .backup/{os.path.basename(theirs_backup)}", "info")
                else:
                    if os.path.exists(src_path):
                        shutil.copy2(src_path, theirs_backup)
                        self.write_log(f"💾 Backup THEIRS (worktree): {f_rel} -> .backup/{os.path.basename(theirs_backup)}", "info")
                    else:
                        self.write_log(f"ℹ️ No THEIRS stage for {f_rel} (may be pre-merge state).", "info")
            except Exception as e_theirs:
                self.write_log(f"⚠️ Failed to backup THEIRS for {f_rel}: {e_theirs}", "warning")

    def prompt_multi_conflict_resolution(self, conflicted_files, ours_branch=None, theirs_branch=None, is_pull=False):
        if self.auto_backup_conflicts_var.get():
            self.backup_conflicted_files(conflicted_files, theirs_ref=theirs_branch)
        res_queue = queue.Queue()
        def ask():
            dialog = MultiConflictResolutionDialog(self, conflicted_files, ours_branch, theirs_branch, is_pull)
            self.wait_window(dialog)
            res_queue.put(dialog.result)
        self.after(0, ask)
        return res_queue.get()

    @queue_during_bg_tasks
    def on_merge_all_branches_clicked(self):
        from tkinter import messagebox
        ans = messagebox.askyesno(
            "Confirm Merge All",
            f"Are you sure you want to merge all branches into the '{self.git_service.detect_default_branch()}' branch?\n\n"
            "⚠️ Caution: This will fetch all remote branch data, pull them locally, merge everything into the default branch, and push the result back to origin."
        )
        if not ans:
            return
            
        if not self.git_service.is_git_repo():
            self.write_log("Error: Current workspace is not a valid Git repository.", "error")
            return
            
        original_branch = self.git_service.get_current_branch()
            
        config_path = self.config_path
        config = {}
        token = ""
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                    token = config.get("git_token", "") or config.get("github_token", "")
            except Exception:
                pass
                
        if not token:
            self.write_log("Error: git_token is missing in config.json.", "error")
            return
            
        self.write_log("Starting Maintainer Merge All Branches...", "info")
        self.increment_tasks()
        
        def run():
            import git
            import os
            
            repo_path = self.workspace_path
            try:
                repo = self.git_service.repo
                if not repo:
                    raise RuntimeError("Not a git repository.")
                
                # Fetch first (via _run_lfs_cmd so credential injection / git_helper.py apply)
                self.write_log("Fetching latest branches from remote origin...", "info")
                self.git_service._run_lfs_cmd(["git", "fetch", "origin"])
                
                # Collect all remote branch names
                remote_branches = []
                for ref in repo.references:
                    if ref.path.startswith('refs/remotes/origin/'):
                        branch_name = ref.path.replace('refs/remotes/origin/', '')
                        if branch_name.upper() != 'HEAD':
                            remote_branches.append(branch_name)
                            
                if not remote_branches:
                    raise RuntimeError("No remote branches found.")
                    
                self.write_log(f"Found remote branches: {remote_branches}", "info")
                
                # Ensure we have local counterparts for all remote branches,
                # force-resetting any that already exist to match the remote ref.
                # Skip the currently checked-out branch (cannot force-reset it while checked out).
                current_branch_now = self.git_service.get_current_branch() or ""
                for b in remote_branches:
                    if b == current_branch_now:
                        continue
                    try:
                        self.git_service._run_lfs_cmd(["git", "branch", "-f", b, f"origin/{b}"])
                        self.write_log(f"Local branch '{b}' set to track origin/{b}", "info")
                    except Exception as be:
                        self.write_log(f"Warning: could not reset branch '{b}' to origin/{b}: {be}", "warning")
                        
                main_branch = self.git_service.detect_default_branch()
                other_branches = [b for b in remote_branches if b != main_branch]
                
                # Sequentially checkout other branches and fetch+merge origin/b
                for b in other_branches:
                    self.write_log(f"Checking out and updating branch '{b}'...", "info")
                    self.git_service._run_lfs_cmd(["git", "checkout", b])
                    
                    # Fetch remote then merge, always using merge strategy with -Xtheirs
                    try:
                        self.git_service._run_lfs_cmd(["git", "fetch", "origin", b])
                        self.git_service._run_lfs_cmd(["git", "merge", f"origin/{b}", "--no-edit", "-Xtheirs"])
                        self.write_log(f"Merged remote origin/{b} into local '{b}' successfully.", "success")
                    except Exception as pull_err:
                        self.write_log(f"Warning: merge for '{b}' failed, attempting to resolve conflicts: {pull_err}", "warning")
                        # If merge failed due to unresolved conflicts, resolve using theirs
                        conflicted_paths = self.git_service.get_merge_conflicts()
                        if conflicted_paths:
                            for f in conflicted_paths:
                                try:
                                    self.git_service._run_lfs_cmd(["git", "checkout", "--theirs", "--", f])
                                    self.git_service._run_lfs_cmd(["git", "add", f])
                                except Exception:
                                    pass
                            try:
                                self.git_service._run_lfs_cmd(["git", "commit", "-m", f"Merge remote branch origin/{b} (resolved using remote)"])
                                self.write_log(f"Resolved conflicts for '{b}' (kept remote version).", "success")
                            except Exception as commit_err:
                                raise RuntimeError(f"Failed to merge remote branch for '{b}': {commit_err}")
                        else:
                            raise pull_err
                
                # Switch to default branch and fetch+merge origin/<main_branch>
                self.write_log(f"Switching to {main_branch} branch and updating from origin/{main_branch}...", "info")
                self.git_service._run_lfs_cmd(["git", "checkout", main_branch])
                try:
                    self.git_service._run_lfs_cmd(["git", "fetch", "origin", main_branch])
                    self.git_service._run_lfs_cmd(["git", "merge", f"origin/{main_branch}", "--no-edit", "-Xtheirs"])
                    self.write_log(f"{main_branch} branch is up to date / merged remote updates.", "success")
                except Exception as pull_err:
                    self.write_log(f"Warning: merge for {main_branch} failed, attempting auto-resolution: {pull_err}", "warning")
                    conflicted_paths = self.git_service.get_merge_conflicts()
                    if conflicted_paths:
                        for f in conflicted_paths:
                            try:
                                self.git_service._run_lfs_cmd(["git", "checkout", "--theirs", "--", f])
                                self.git_service._run_lfs_cmd(["git", "add", f])
                            except Exception:
                                pass
                        try:
                            self.git_service._run_lfs_cmd(["git", "commit", "-m", f"Merge remote branch origin/{main_branch} (resolved using remote)"])
                            self.write_log(f"Resolved conflicts for {main_branch} (kept remote version).", "success")
                        except Exception as commit_err:
                            raise RuntimeError(f"Failed to merge remote {main_branch} branch: {commit_err}")
                    else:
                        raise pull_err
                        
                # Merge other local branches into default branch one by one
                for b in other_branches:
                    try:
                        main_commit = repo.commit(main_branch)
                        b_commit = repo.commit(b)
                        if repo.is_ancestor(b_commit, main_commit):
                            self.write_log(f"Branch '{b}' is already identical or merged into {main_branch}. Skipping merge.", "info")
                            continue
                    except Exception as e_sha:
                        self.write_log(f"Warning: Could not compare commits for '{b}' and '{main_branch}': {e_sha}", "warning")

                    self.write_log(f"Merging local branch '{b}' into {main_branch}...", "info")
                    conflicted_files = self.git_service.check_merge_conflicts(b)
                    if conflicted_files:
                        self.write_log(f"Conflicts pre-detected while merging '{b}' into {main_branch}! Showing resolution dialog...", "warning")
                        resolutions = self.prompt_multi_conflict_resolution(
                            conflicted_files,
                            ours_branch=main_branch,
                            theirs_branch=b,
                            is_pull=False
                        )
                        if resolutions is None:
                            self.write_log(f"Merge of branch '{b}' cancelled by user. Aborting...", "warning")
                            raise RuntimeError(f"Merge cancelled by user on branch '{b}'.")
                            
                        self.write_log(f"Merging branch '{b}' with resolutions...", "info")
                        self.git_service.merge_branch_with_resolutions(b, resolutions)
                        self.write_log(f"Branch '{b}' merged into {main_branch} successfully with resolutions.", "success")
                    else:
                        self.write_log(f"No conflicts detected. Performing standard merge for branch '{b}'...", "info")
                        try:
                            self.git_service.merge_branch(b)
                            self.write_log(f"Branch '{b}' merged into {main_branch} successfully.", "success")
                        except MergeConflictError as mce:
                            self.write_log(f"Merge conflict occurred while merging '{b}' into {main_branch}. Showing resolution dialog...", "warning")
                            resolutions = self.prompt_multi_conflict_resolution(
                                mce.conflicted_files,
                                ours_branch=main_branch,
                                theirs_branch=b,
                                is_pull=False
                            )
                            if resolutions is None:
                                self.write_log(f"Merge of branch '{b}' cancelled by user. Aborting...", "warning")
                                self.git_service.abort_merge()
                                raise RuntimeError(f"Merge cancelled by user on branch '{b}'.")
                                
                            self.write_log("Applying resolutions to complete merge...", "info")
                            self.git_service.resolve_conflicts_and_commit(b, resolutions)
                            self.write_log(f"Branch '{b}' merged into {main_branch} successfully with resolutions.", "success")
                        
                # git push -u origin <main_branch>
                self.write_log(f"Pushing {main_branch} branch to origin...", "info")
                self.git_service._run_lfs_cmd(["git", "push", "-u", "origin", main_branch])
                self.write_log(f"Successfully pushed {main_branch} branch to origin.", "success")
                
                # Return to the original branch state (ensure checkout)
                if original_branch:
                    self.write_log(f"Returning to original branch '{original_branch}'...", "info")
                    try:
                        self.git_service.switch_branch(original_branch, force=False)
                    except Exception as se:
                        print(f"Failed to switch back to original branch '{original_branch}': {se}")
                
                def on_done():
                    self.refresh_dashboard()
                    self.refresh_file_list()
                    self.refresh_history()
                    self.load_branches_in_combo()
                    self.write_log(f"🎉 Merge all branches into {main_branch} complete!", "success")
                    
                self.task_queue.put(('success', "All branches merged and pushed successfully!", on_done))
                
            except Exception as e:
                if original_branch:
                    try:
                        self.git_service.switch_branch(original_branch, force=False)
                    except Exception:
                        pass
                self.task_queue.put(('error', f"Merge all branches failed:\n{e}", None))
            finally:
                self.decrement_tasks()
                
        threading.Thread(target=run, daemon=True).start()

    @queue_during_bg_tasks
    def on_make_repo_clicked(self):
        import subprocess
        
        repo_name = self.ent_new_repo_name.get().strip()
        if not repo_name:
            self.write_log("Repository name cannot be empty.", "error")
            return
            
        config_path = self.config_path
        if not os.path.exists(config_path):
            self.write_log("config.json file does not exist.", "error")
            return
            
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config = json.load(f)
        except Exception as e:
            self.write_log(f"Failed to read config.json: {e}", "error")
            return
            
        token = config.get("git_token", "") or config.get("github_token", "")
        default_local_path = config.get("default_local_path", "D:\\github")
        organization_name = config.get("organization_name", "")
        
        provider = create_provider(config)
        server_name = provider.get_name().capitalize()
        
        if not token:
            self.write_log(f"No git token configured. Please set git_token in config.json.", "error")
            return
        
        if not os.path.exists(default_local_path):
            try:
                os.makedirs(default_local_path, exist_ok=True)
            except Exception as e:
                self.write_log(f"Failed to create default local path {default_local_path}: {e}", "error")
                return
                
        local_repo_path = os.path.abspath(os.path.join(default_local_path, repo_name))
        if os.path.exists(local_repo_path):
            self.write_log(f"Error: Local repository path already exists: {local_repo_path}", "error")
            return
            
        hooks_path = os.path.join(local_repo_path, ".git", "hooks")
        disabled_hooks_path = os.path.join(local_repo_path, ".git", "hooks.disabled")
            
        self.write_log(f"Starting repository creation: {repo_name}", "info")
        self.increment_tasks()
        
        def run():
            try:
                self.write_log(f"Connecting to {server_name}...", "info")
                username = provider.get_username(token)
                if not username:
                    raise RuntimeError(f"Authentication with {server_name} failed: could not resolve username")
                self.write_log(f"Authenticated as user: {username}", "info")
                
                self.write_log(f"Creating repository on {server_name}...", "info")
                clone_url, html_url = provider.create_repository(token, repo_name, organization_name, private=True)
                self.write_log(f"Created repository on {server_name}.", "success")
                
                if clone_url.startswith("https://"):
                    clone_url = clone_url.replace("https://", f"https://x-access-token:{token}@", 1)
                elif clone_url.startswith("http://"):
                    clone_url = clone_url.replace("http://", f"http://x-access-token:{token}@", 1)
                
                self.write_log(f"Cloning repository to {local_repo_path}...", "info")
                import git
                repo = git.Repo.clone_from(clone_url, local_repo_path)
                self.write_log("Clone completed successfully.", "success")
                
                # 7. Initialize Git LFS in the repository via CLI subprocess
                self.write_log("Initializing Git LFS in cloned repository...", "info")
                returncode, stdout, stderr = run_git_subprocess(["git", "lfs", "install"], cwd=local_repo_path, check=False)
                if returncode != 0:
                    self.write_log(f"Warning: git lfs install failed: {stderr}", "warning")
                else:
                    self.write_log("Git LFS initialized successfully.", "success")
                    
                # Temporarily disable ALL git hooks by renaming the hooks folder to prevent hook execution failures (e.g. WSL path errors)
                if os.path.exists(hooks_path):
                    try:
                        os.rename(hooks_path, disabled_hooks_path)
                        self.write_log("Temporarily disabled Git hooks for initial setup.", "info")
                    except Exception as he:
                        self.write_log(f"Warning: Failed to temporarily rename hooks folder: {he}", "warning")
                    
                # Disable hooks temporarily during initial setup commits to prevent hook errors
                with repo.config_writer() as writer:
                    writer.set_value("core", "hooksPath", "/dev/null")
                    
                # 8. Copy template files recursively
                self.write_log("Copying template files to workspace...", "info")
                template_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "template")
                if os.path.exists(template_path):
                    self._copy_template_dir(template_path, local_repo_path)
                    self.write_log("Templates copied successfully (renaming '_' to '.' prefixed files).", "success")
                else:
                    self.write_log("Warning: 'template' directory not found in application path.", "warning")
                    
                # 9. Staging template files via GitPython
                self.write_log("Staging template files...", "info")
                repo.git.add(all=True)
                
                # 10. Committing template files
                self.write_log("Committing template files...", "info")
                author = git.Actor(username, f"{username}@users.noreply.github.com")
                repo.index.commit("Initial commit", author=author, committer=author)
                self.write_log("Initial commit created successfully.", "success")
                
                # 11. Push main branch (new repos always use main)
                try:
                    if repo.active_branch.name != "main":
                        repo.git.branch("-M", "main")
                except Exception:
                    pass
                    
                self.write_log("Pushing main branch to origin...", "info")
                returncode, stdout, stderr = run_git_subprocess(["git", "push", "-u", "origin", "main"], cwd=local_repo_path, check=False)
                if returncode != 0:
                    raise RuntimeError(f"Failed to push main branch: {stderr}")
                self.write_log("Successfully pushed initial commit to main branch.", "success")
                
                # 12. Create and switch to developer branch
                self.write_log(f"Creating and switching to developer branch '{username}'...", "info")
                repo.create_head(username)
                repo.git.checkout(username)
                
                # 13. Committing and pushing developer branch files (empty commit allowed)
                self.write_log("Committing files on developer branch...", "info")
                repo.index.commit("Initial commit on this branch", author=author, committer=author)
                
                self.write_log(f"Pushing developer branch '{username}' to origin...", "info")
                returncode, stdout, stderr = run_git_subprocess(["git", "push", "-u", "origin", username], cwd=local_repo_path, check=False)
                if returncode != 0:
                    raise RuntimeError(f"Failed to push developer branch: {stderr}")
                self.write_log(f"Successfully pushed branch '{username}' to origin.", "success")
                
                # Restore Git hooks folder for normal development operations
                if os.path.exists(disabled_hooks_path):
                    try:
                        os.rename(disabled_hooks_path, hooks_path)
                        self.write_log("Re-enabled Git hooks for future operations.", "info")
                    except Exception as he:
                        self.write_log(f"Warning: Failed to restore hooks folder: {he}", "warning")
                
                # Re-enable hooks for normal development operations
                with repo.config_writer() as writer:
                    writer.remove_option("core", "hooksPath")
                
                # Optimize credential helper by cleaning remote URL and configuring credentials
                try:
                    temp_service = GitService(local_repo_path, self.config_path)
                    temp_service.optimize_credential_helper(username)
                    self.write_log("Configured Git Credential Manager for this repository.", "success")
                except Exception as oe:
                    self.write_log(f"Warning: Failed to optimize credential helper: {oe}", "warning")
                
                # 14. Save new workspace path to config.json
                self.write_log("Updating workspace path in config...", "info")
                self.save_workspace_to_config(local_repo_path)
                
                # 15. Reflect new repository in GUI Dashboard
                def on_done():
                    self.workspace_path = local_repo_path
                    self.git_service = GitService(local_repo_path, self.config_path)
                    
                    # Update local path entry text
                    self.ent_local_dir.delete(0, tk.END)
                    self.ent_local_dir.insert(0, os.path.normpath(local_repo_path))
                    
                    # Refresh all views
                    self.refresh_dashboard()
                    self.refresh_file_list()
                    self.refresh_history()
                    self.load_branches_in_combo()
                    self.write_log(f"🎉 Maintainer setup complete! Workspace switched to: {local_repo_path}", "success")
                    
                    # Switch view to Dashboard so the user sees the newly set repository path and clean remote URL
                    self.switch_view(0)
                    self.trigger_auto_sync_if_enabled()
                    
                self.task_queue.put(('success', f"Repository '{repo_name}' created successfully!", on_done))
                
            except Exception as e:
                try:
                    if os.path.exists(disabled_hooks_path):
                        os.rename(disabled_hooks_path, hooks_path)
                    if 'repo' in locals() and repo:
                        with repo.config_writer() as writer:
                            writer.remove_option("core", "hooksPath")
                except Exception:
                    pass
                self.task_queue.put(('error', f"Maintainer setup failed:\n{e}", None))
            finally:
                self.decrement_tasks()
                
        threading.Thread(target=run, daemon=True).start()
                
    @queue_during_bg_tasks
    def refresh_history(self):
        if getattr(self, 'is_refreshing_history', False):
            return
        children = self.hist_tree.get_children()
        if children:
            self.hist_tree.delete(*children)
        self._history_commit_map = {}
        if hasattr(self, "btn_hist_desc"):
            self.btn_hist_desc.config(text="Description")
            self.btn_hist_desc.state(["disabled"])
            
        if not self.git_service.is_git_repo():
            return

        self.is_refreshing_history = True

        def run():
            try:
                current_hash = self.git_service.get_current_commit_hash()
                history = self.git_service.get_history()

                def update_gui():
                    ch = self.hist_tree.get_children()
                    if ch:
                        self.hist_tree.delete(*ch)
                    self._history_commit_map = {}
                    for commit in history:
                        tags = ()
                        if current_hash and commit['hash'] == current_hash:
                            tags = ("current_commit",)

                        summary_line = commit.get('summary')
                        if summary_line is None:
                            summary_line, _ = GitService.split_commit_message(commit.get('message', ''))

                        item_id = self.hist_tree.insert("", "end", values=(
                            commit['hash'],
                            commit['author'],
                            commit['date'],
                            summary_line,
                        ), tags=tags)
                        self._history_commit_map[item_id] = commit

                self.task_queue.put(('callback', None, update_gui))
            except Exception as e:
                err_msg = str(e)
                self.task_queue.put(('callback', None, lambda m=err_msg: self.write_log(f"Failed to retrieve history: {m}", "error")))
            finally:
                self.is_refreshing_history = False

        threading.Thread(target=run, daemon=True).start()

    def on_history_select(self, event=None):
        if not hasattr(self, "btn_hist_desc"):
            return
        sel = self.hist_tree.selection()
        if not sel:
            self.btn_hist_desc.config(text="Description")
            self.btn_hist_desc.state(["disabled"])
            return
        self.btn_hist_desc.state(["!disabled"])
        commit = self._history_commit_map.get(sel[0]) or {}
        desc = (commit.get("description") or "").strip()
        if desc:
            line_cnt = sum(1 for ln in desc.splitlines() if ln.strip())
            self.btn_hist_desc.config(text=f"Description ({line_cnt})")
        else:
            self.btn_hist_desc.config(text="Description")

    def show_selected_history_description(self):
        sel = self.hist_tree.selection()
        if not sel:
            self.write_log("Select a commit row to inspect its description.", "warning")
            return
        commit = self._history_commit_map.get(sel[0])
        if not commit:
            return
        summary = commit.get("summary")
        description = commit.get("description")
        if summary is None:
            summary, description = GitService.split_commit_message(commit.get("message", ""))
        meta_text = f"Version: {commit.get('hash', '')}  |  Designer: {commit.get('author', '')}  |  Date: {commit.get('date', '')}"
        dlg = CommitDescriptionDialog(
            self,
            summary_text=summary,
            description_text=description or "",
            readonly=True,
            title=f"Commit Description — {commit.get('hash', '')}",
            meta_text=meta_text,
        )
        self.wait_window(dlg)

    def on_history_double_click(self, event):
        item = self.hist_tree.identify_row(event.y)
        if item:
            self.hist_tree.selection_set(item)
            self.restore_version()

    @queue_during_bg_tasks
    def restore_version(self):
        selected_item = self.hist_tree.selection()
        if not selected_item:
            self.write_log("Select a version to restore.", "warning")
            return
            
        values = self.hist_tree.item(selected_item[0], 'values')
        commit_hash = values[0]
        desc = values[3]
        
        ans = messagebox.askyesno(
            "Confirm Restore", 
            f"Are you sure you want to restore workspace files to version '{commit_hash}'?\n"
            f"Description: '{desc}'\n\n"
            f"⚠️ Caution: Local unsaved modifications will be overwritten."
        )
        if not ans:
            return
            
        self.btn_restore.state(["disabled"])
        old_branch = self.cb_branch.get()
        
        # Determine containing branches of target commit hash
        containing_branches = self.git_service.get_branches_containing_commit(commit_hash)
        
        target_branch = None
        if containing_branches:
            if old_branch in containing_branches:
                target_branch = old_branch
            else:
                dialog = BranchSelectionDialog(self, containing_branches, self.git_service.detect_default_branch())
                self.wait_window(dialog)
                target_branch = dialog.selected_branch
                if not target_branch:
                    self.btn_restore.state(["!disabled"])
                    self.write_log("Version restore cancelled by user (Branch selection cancelled).", "warning")
                    return
                    
        def run():
            self.increment_tasks()
            try:
                try:
                    self.git_service.restore_version(commit_hash)
                    
                    def on_done():
                        self.refresh_file_list()
                        self.refresh_history()
                        self.load_branches_in_combo()
                        
                        old_display = old_branch if old_branch else "Detached HEAD"
                        new_display = target_branch if target_branch else "Detached HEAD"
                        self.write_log(f"✅ Successfully restored workspace files to version {commit_hash} (Detached HEAD state)", "success")
                        if old_display != new_display:
                            self.write_log(f"🔄 ACTIVE BRANCH CHANGED: [{old_display}] ➡️ [{new_display}]", "success")
                        else:
                            self.write_log(f"📌 ACTIVE BRANCH: [{new_display}]", "success")
                    self.task_queue.put(('success', f"Successfully restored to version {commit_hash}!", on_done))
                except Exception as e:
                    self.task_queue.put(('error', f"Failed to restore version:\n{e}", None))
            finally:
                self.decrement_tasks()
                
        threading.Thread(target=run, daemon=True).start()

    @queue_during_bg_tasks
    def restore_latest(self):
        ans = messagebox.askyesno("Confirm Return", "Do you want to discard checked-out state and return files to latest master/main branch?")
        if not ans:
            return
            
        self.btn_restore_latest.state(["disabled"])
        prev_branch = getattr(self, 'last_active_branch', "")
        
        def run():
            self.increment_tasks()
            try:
                try:
                    self.git_service.restore_latest(prev_branch)
                    def on_done():
                        self.refresh_file_list()
                        self.refresh_history()
                        self.load_branches_in_combo()
                    
                    msg = f"Successfully returned to latest version trunk (Branch: {prev_branch})!" if prev_branch else "Successfully returned to latest version trunk!"
                    self.task_queue.put(('success', msg, on_done))
                except Exception as e:
                    self.task_queue.put(('error', f"Failed to restore latest:\n{e}", None))
            finally:
                self.decrement_tasks()
                
        threading.Thread(target=run, daemon=True).start()

    def show_git_graph(self):
        if not self.git_service.is_git_repo():
            messagebox.showwarning("No Repository", "Current workspace is not a valid Git repository.")
            return

        git_exe = "git"
        if hasattr(self, 'git_service') and self.git_service and getattr(self.git_service, 'git_path', None):
            if os.path.exists(self.git_service.git_path):
                git_exe = self.git_service.git_path

        cmd_str = f'start "Git-Graph" cmd /K ""{git_exe}" log --graph --all --decorate"'
        import subprocess
        try:
            subprocess.Popen(cmd_str, shell=True, cwd=self.workspace_path)
            self.write_log("Successfully launched Git Graph terminal.", "success")
        except Exception as e:
            self.write_log(f"Failed to launch Git Graph terminal: {e}", "error")

    def browse_git_graph(self):
        if not self.git_service.is_git_repo():
            messagebox.showwarning("No Repository", "Current workspace is not a valid Git repository.")
            return

        url = self.git_service.get_remote_url()
        if not url:
            url = self.ent_remote_url.get().strip() if hasattr(self, 'ent_remote_url') else ""

        if not url:
            messagebox.showwarning("Invalid Remote", "No remote URL configured.")
            return

        provider = detect_provider(url, {})
        graph_url = provider.get_network_graph_url(url)

        if not graph_url:
            messagebox.showwarning("Invalid Remote", "Could not generate network graph URL.")
            return

        import webbrowser
        try:
            webbrowser.open(graph_url)
            server_name = provider.get_name().capitalize()
            self.write_log(f"Opened {server_name} Network graph: {graph_url}", "success")
        except Exception as e:
            self.write_log(f"Failed to open browser: {e}", "error")

    def on_file_selected_change(self):
        # 1. Update BOM and Diff button activation state based on selection & background task status
        selected_items = self.tree.selection()
        is_bom_enabled = False
        is_diff_enabled = False
        
        if getattr(self, 'bg_tasks_count', 0) == 0 and len(selected_items) == 1:
            values = self.tree.item(selected_items[0], 'values')
            if values:
                filepath = values[0].replace("\\", "/")
                ext = os.path.splitext(filepath)[1].lower()
                if ext == '.sldasm':
                    is_bom_enabled = True
                if ext in ('.sldprt', '.slddrw'):
                    is_diff_enabled = True
        
        if is_bom_enabled:
            self.btn_bom.state(["!disabled"])
        else:
            self.btn_bom.state(["disabled"])
            
        if hasattr(self, 'btn_diff'):
            if is_diff_enabled:
                self.btn_diff.state(["!disabled"])
            else:
                self.btn_diff.state(["disabled"])

        # 2. Existing view 1 CAD thumbnail preview logic
        if getattr(self, 'current_view_index', 0) != 1:
            self.preview_container.pack_forget()
            self._current_preview_image = None
            return

        if len(selected_items) == 1:
            values = self.tree.item(selected_items[0], 'values')
            if values:
                filepath = values[0].replace("\\", "/")
                ext = os.path.splitext(filepath)[1].lower()
                if ext in ('.sldprt', '.sldasm', '.slddrw'):
                    full_path = os.path.join(self.workspace_path, filepath)
                    self.show_cad_thumbnail(full_path)
                    return

        self.preview_container.pack_forget()
        self._current_preview_image = None

    def show_cad_thumbnail(self, full_path):
        import threading
        if not hasattr(self, '_preview_request_id'):
            self._preview_request_id = 0
        self._preview_request_id += 1
        req_id = self._preview_request_id

        def bg_extract():
            try:
                import comtypes
                comtypes.CoInitialize()
                try:
                    img = self.extract_cad_thumbnail(full_path)
                    if img and req_id == self._preview_request_id:
                        self.after(0, lambda: self.display_thumbnail_in_canvas(img))
                    elif not img and req_id == self._preview_request_id:
                        self.after(0, lambda: self.preview_container.pack_forget())
                        self._current_preview_image = None
                finally:
                    comtypes.CoUninitialize()
            except Exception:
                if req_id == self._preview_request_id:
                    self.after(0, lambda: self.preview_container.pack_forget())
                    self._current_preview_image = None

        threading.Thread(target=bg_extract, daemon=True).start()

    def extract_cad_thumbnail(self, full_path):
        import os
        if not os.path.exists(full_path):
            return None

        # 1. Try legacy OLE preview extraction
        try:
            import olefile
            if olefile.isOleFile(full_path):
                with olefile.OleFileIO(full_path) as ole:
                    png_stream = None
                    for stream in ole.listdir():
                        if len(stream) > 0 and stream[-1].lower() == 'previewpng':
                            png_stream = stream
                            break
                    if png_stream:
                        data = ole.openstream(png_stream).read()
                        from PIL import Image
                        import io
                        img = Image.open(io.BytesIO(data))
                        return img.copy()
        except Exception:
            pass

        # 2. Try Windows Shell COM extraction
        if IShellItemImageFactory is not None:
            try:
                from ctypes import POINTER, byref, cast, windll
                from ctypes.wintypes import SIZE, HANDLE, HBITMAP
                import win32ui
                import win32gui
                from PIL import Image

                shell32 = windll.shell32
                SIIGBF_RESIZETOFIT = 0x00000000

                h_siif = HANDLE()
                # Use standard Windows backslash path format
                full_path_win = os.path.abspath(full_path).replace('/', '\\')
                hr = shell32.SHCreateItemFromParsingName(full_path_win, None, byref(IShellItemImageFactory._iid_), byref(h_siif))
                if hr >= 0:
                    shell_item_factory = cast(h_siif, POINTER(IShellItemImageFactory))
                    h_bitmap = shell_item_factory.GetImage(SIZE(256, 256), SIIGBF_RESIZETOFIT)
                    if h_bitmap:
                        bmp = win32ui.CreateBitmapFromHandle(h_bitmap)
                        bmp_info = bmp.GetInfo()
                        w = bmp_info['bmWidth']
                        h = bmp_info['bmHeight']
                        bmp_str = bmp.GetBitmapBits(True)
                        img = Image.frombuffer('RGB', (w, h), bmp_str, 'raw', 'BGRX', 0, 1)
                        img_copy = img.copy()
                        win32gui.DeleteObject(h_bitmap)
                        return img_copy
            except Exception:
                pass

        return None

    def display_thumbnail_in_canvas(self, img):
        from PIL import ImageTk, Image
        self._current_preview_image = img.copy()
        
        img_scaled = img.resize((180, 135), Image.Resampling.LANCZOS)
        self._preview_photo = ImageTk.PhotoImage(img_scaled)
        self.preview_canvas.delete("all")
        self.preview_canvas.create_image(0, 0, anchor="nw", image=self._preview_photo)
        try:
            self.preview_container.pack(fill="x", padx=10, pady=(12, 4), after=self.btn_history)
        except Exception:
            self.preview_container.pack(fill="x", padx=10, pady=(12, 4))

    def on_preview_clicked(self, event=None):
        if hasattr(self, '_current_preview_image') and self._current_preview_image:
            try:
                import io
                import win32clipboard
                
                # Convert PIL Image to DIB bytes
                output = io.BytesIO()
                self._current_preview_image.convert("RGB").save(output, "BMP")
                data = output.getvalue()[14:]  # Remove the 14-byte BMP file header
                output.close()
                
                win32clipboard.OpenClipboard()
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardData(win32clipboard.CF_DIB, data)
                finally:
                    win32clipboard.CloseClipboard()
                    
                self.write_log("Copied thumbnail image to clipboard.", "success")
            except Exception as e:
                self.write_log(f"Failed to copy image to clipboard: {e}", "error")

    @queue_during_bg_tasks
    def show_lfs_cleanup_wizard(self):
        if not self.git_service.is_git_repo():
            messagebox.showerror("Error", "Not a valid Git repository.")
            return
        LfsCleanupWizardDialog(self, self.git_service)

    @queue_during_bg_tasks
    def sync_repository(self, on_success_callback=None, silent=False):
        # --- Step 1: Check for open SolidWorks files ---
        if silent:
            # Fast non-blocking check on GUI thread; full COM check runs inside worker thread
            if getattr(self, 'last_open_files', None):
                self.write_log("Auto Sync aborted: SolidWorks files are currently open.", "warning")
                return
            open_docs = []
        else:
            try:
                open_docs = self.sw_service.get_all_open_documents()
            except Exception:
                open_docs = []

        if open_docs:
                
            # Build file list summary for the dialog
            file_list = "\n".join(
                f"  • {doc['title']}" + (" (⚠️ Unsaved changes)" if doc['dirty'] else "")
                for doc in open_docs
            )
            ans = messagebox.askyesnocancel(
                "SolidWorks Open Files Detected",
                f"The following files are open in SolidWorks:\n\n{file_list}\n\n"
                f"[Yes] Save and close files\n"
                f"[No] Close files without saving (discard changes)\n"
                f"[Cancel] Cancel synchronization operation"
            )

            if ans is None:
                # Cancel — abort sync entirely
                return

            sw = self.sw_service._get_sw_app()
            if sw:
                orig_ref_prompt = True
                orig_warn_save = False
                orig_rebuild_err = False
                orig_load_ext_ref = 0
                orig_lightweight_resolve = 0
                orig_large_assembly_resolve = 0
                try:
                    orig_ref_prompt = sw.GetUserPreferenceToggle(15)   # swExtRefNoPromptOrSave
                    orig_warn_save = sw.GetUserPreferenceToggle(249)    # swWarnSaveUpdateErrors
                    orig_rebuild_err = sw.GetUserPreferenceToggle(119)  # swShowErrorsEveryRebuild
                    orig_load_ext_ref = sw.GetUserPreferenceIntegerValue(242) # swLoadExternalReferences
                    orig_lightweight_resolve = sw.GetUserPreferenceIntegerValue(243) # swAssemblyLoadLightweightResolve
                    orig_large_assembly_resolve = sw.GetUserPreferenceIntegerValue(245) # swLargeAssemblyModeResolveLightweight
                    
                    sw.SetUserPreferenceToggle(15, True)   # Suppress reference prompts
                    sw.SetUserPreferenceToggle(249, False) # Suppress save update warnings
                    sw.SetUserPreferenceToggle(119, False) # Suppress rebuild error dialogs
                    sw.SetUserPreferenceIntegerValue(246, 1) # Continue on rebuild errors
                    sw.SetUserPreferenceIntegerValue(242, 1) # Load all references silently
                    sw.SetUserPreferenceIntegerValue(243, 1) # Resolve lightweight silently
                    sw.SetUserPreferenceIntegerValue(245, 1) # Resolve large assembly lightweight silently
                except Exception as pref_e:
                    print(f"Warning: Failed to set user preferences: {pref_e}")

                try:
                    import time, os

                    # Collect all titles of documents we want to explicitly close
                    target_titles = set()
                    for doc in open_docs:
                        t = doc.get('title')
                        if t:
                            target_titles.add(t)

                    # Step 1: Save any docs that need saving (ans is True)
                    if ans is True:
                        for doc in open_docs:
                            doc_obj = doc.get('doc_obj')
                            if not doc_obj:
                                continue
                            try:
                                doc_obj.Save3(5, 0, 0)  # swSaveAsOptions_Silent (1) | swSaveAsOptions_SaveReferenced (4)
                            except Exception:
                                try:
                                    doc_obj.Save()
                                except Exception:
                                    pass

                    time.sleep(0.1)

                    # Step 2: Close the target documents using QuitDoc FIRST.
                    # This releases the active document lock and parent-child reference links.
                    for doc in open_docs:
                        title = doc.get('title', '')
                        if not title:
                            continue
                        try:
                            sw.QuitDoc(title)
                            base_title, _ = os.path.splitext(title)
                            if base_title != title:
                                sw.QuitDoc(base_title)
                        except Exception as ce:
                            print(f"DEBUG: Failed to close {title}: {ce}")

                    # Allow SolidWorks to settle and release COM reference locks
                    time.sleep(0.15)

                    # Step 3: Clean up all REMAINING open documents (referenced/linked assemblies and skeletons)
                    # using a dependency-aware iterative cleanup loop to avoid reference prompts.
                    try:
                        iteration = 0
                        last_doc_count = -1
                        stuck_count = 0
                        
                        while iteration < 10:  # Try up to 10 passes to resolve nested references
                            try:
                                all_open = sw.GetDocuments()
                            except Exception:
                                val = getattr(sw, 'GetDocuments')
                                all_open = val() if callable(val) else val
                            
                            if not all_open:
                                break
                            
                            current_count = len(all_open)
                            if current_count == last_doc_count:
                                stuck_count += 1
                                if stuck_count > 2:
                                    break
                            else:
                                stuck_count = 0
                            last_doc_count = current_count
                            
                            parent_docs = []  # assemblies and drawings
                            child_docs = []   # parts
                            
                            for d in all_open:
                                try:
                                    try:
                                        d_title = d.GetTitle()
                                    except Exception:
                                        d_title = getattr(d, 'GetTitle')
                                    if not d_title:
                                        continue
                                    try:
                                        dtype = d.GetType()
                                    except Exception:
                                        dtype = getattr(d, 'GetType')
                                        if callable(dtype):
                                            dtype = dtype()
                                            
                                    title_lower = d_title.lower()
                                    if dtype in (2, 3) or title_lower.endswith(".sldasm") or title_lower.endswith(".slddrw"):
                                        parent_docs.append((d, d_title))
                                    else:
                                        child_docs.append((d, d_title))
                                except Exception:
                                    pass
                            
                            closed_any = False
                            # Close parents first to release reference locks on children
                            for d, d_title in parent_docs:
                                try:
                                    sw.QuitDoc(d_title)
                                    base_d_title, _ = os.path.splitext(d_title)
                                    if base_d_title != d_title:
                                        sw.QuitDoc(base_d_title)
                                    closed_any = True
                                except Exception:
                                    pass
                                    
                            if closed_any:
                                time.sleep(0.05)
                                
                            # Close children
                            for d, d_title in child_docs:
                                try:
                                    sw.QuitDoc(d_title)
                                    base_d_title, _ = os.path.splitext(d_title)
                                    if base_d_title != d_title:
                                        sw.QuitDoc(base_d_title)
                                    closed_any = True
                                except Exception:
                                    pass
                                    
                            if not closed_any:
                                break
                            time.sleep(0.05)
                            iteration += 1
                    except Exception as e_post:
                        print(f"Warning: Failed to cleanup remaining referenced docs: {e_post}")

                finally:
                    # Restore user preferences to original state
                    try:
                        sw.SetUserPreferenceToggle(15, orig_ref_prompt)
                        sw.SetUserPreferenceToggle(249, orig_warn_save)
                        sw.SetUserPreferenceToggle(119, orig_rebuild_err)
                        sw.SetUserPreferenceIntegerValue(242, orig_load_ext_ref)
                        sw.SetUserPreferenceIntegerValue(243, orig_lightweight_resolve)
                        sw.SetUserPreferenceIntegerValue(245, orig_large_assembly_resolve)
                    except:
                        pass

        # --- Step 2: Proceed with git sync in background thread ---
        self.btn_sync.config(text="Syncing...")
        self.btn_sync.state(["disabled"])
        if hasattr(self, 'btn_cleanup_lfs'):
            self.btn_cleanup_lfs.state(["disabled"])
        
        def run():
            if silent:
                try:
                    bg_open_docs = self.sw_service.get_all_open_documents()
                except Exception:
                    bg_open_docs = []
                if bg_open_docs:
                    def abort_silent():
                        self.btn_sync.config(text="Get Latest Version (Sync)")
                        self.btn_sync.state(["!disabled"])
                        if hasattr(self, 'btn_cleanup_lfs'):
                            self.btn_cleanup_lfs.state(["!disabled"])
                        self.write_log("Auto Sync aborted: SolidWorks files are currently open.", "warning")
                    self.task_queue.put(('callback', None, abort_silent))
                    return

            self.increment_tasks()
            try:
                # --- Step 0: keep the separate SolidWorks template/library/settings
                # repository up to date as well.  Conflicts there are resolved
                # automatically in favour of the remote version.
                try:
                    lib_url, _lib_path = self._sw_library_settings()
                    if lib_url:
                        # Skipped silently when the library was synced moments ago.
                        self.sync_sw_library(force=False)
                except Exception as lib_e:
                    self.write_log(f"SolidWorks library sync failed: {lib_e}", "warning")

                try:
                    self.git_service._run_lfs_cmd(["git", "fetch", "origin"])
                    branch = self.git_service.get_current_branch()
                    if not branch:
                        raise RuntimeError("Cannot sync/pull because you are not currently on a branch (detached HEAD).")

                    # --- Check if the current branch exists on remote ---
                    # If not, push the local branch to remote first so that pull can proceed.
                    remote_hash = self.git_service.get_branch_tip_commit(f"origin/{branch}")
                    if not remote_hash:
                        self.write_log(
                            f"Remote branch 'origin/{branch}' does not exist. Pushing local branch to remote first...",
                            "info"
                        )
                        try:
                            self.git_service._run_lfs_cmd(["git", "push", "-u", "origin", branch])
                            self.write_log(f"Successfully pushed local branch '{branch}' to remote.", "success")
                            # Re-fetch to update remote tracking refs
                            self.git_service._run_lfs_cmd(["git", "fetch", "origin"])
                            remote_hash = self.git_service.get_branch_tip_commit(f"origin/{branch}")
                        except Exception as push_e:
                            raise RuntimeError(f"Failed to push local branch '{branch}' to remote: {push_e}")

                    # --- Version comparison: skip pull if already up-to-date ---
                    try:
                        local_hash = self.git_service.get_branch_tip_commit(branch)
                        if local_hash and remote_hash and local_hash == remote_hash:
                            self.write_log(
                                f"Already up-to-date with remote (local=remote={local_hash[:7]}). Pull skipped.",
                                "info"
                            )
                            def on_complete_skip():
                                self.refresh_dashboard()
                                if on_success_callback:
                                    on_success_callback()
                            self.task_queue.put(('callback', None, on_complete_skip))
                            return
                    except Exception as ver_e:
                        self.write_log(f"Version comparison skipped ({ver_e}). Proceeding with pull...", "info")
                    # ---------------------------------------------------------

                    conflicted_files = self.git_service.check_merge_conflicts(f"origin/{branch}")
                    if conflicted_files:
                        self.write_log(f"Conflicts pre-detected in {len(conflicted_files)} files! Showing resolution dialog...", "warning")
                        resolutions = self.prompt_multi_conflict_resolution(
                            conflicted_files,
                            is_pull=True
                        )
                        if resolutions is None:
                            self.write_log("Sync cancelled by user.", "warning")
                            return
                            
                        self.write_log("Applying resolutions and completing sync...", "info")
                        res = self.git_service.sync_pull_with_resolutions(resolutions)
                    else:
                        self.write_log("No conflicts detected. Performing standard pull...", "info")
                        try:
                            res = self.git_service.sync_pull_clean()
                        except MergeConflictError as mce:
                            self.write_log("Merge conflict occurred during pull. Showing resolution dialog...", "warning")
                            resolutions = self.prompt_multi_conflict_resolution(
                                mce.conflicted_files,
                                is_pull=True
                            )
                            if resolutions is None:
                                self.write_log("Sync cancelled by user. Aborting merge...", "warning")
                                self.git_service.abort_merge()
                                return
                            
                            self.write_log("Applying resolutions to complete sync...", "info")
                            self.git_service.resolve_conflicts_and_commit(f"origin/{branch}", resolutions)
                            res = "Sync complete after resolving conflicts."
                        
                    def on_complete():
                        self.refresh_dashboard()
                        if on_success_callback:
                            on_success_callback()
                    self.task_queue.put(('success', f"Synchronization complete:\n{res}", on_complete))
                except Exception as e:
                    self.task_queue.put(('error', f"Sync failed:\n{e}", None))
            finally:
                self.decrement_tasks()
                
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------------
    # SolidWorks templates / library / settings repository
    # ------------------------------------------------------------------
    def _sw_library_settings(self):
        """Return (remote_url, local_path) of the SolidWorks library repository."""
        config_data = self.load_config_data()
        url = str(config_data.get("sw_library_repo_url") or "").strip()
        path = str(config_data.get("sw_library_local_path") or "").strip()
        if not path:
            path = resolve_sw_library_local_path(config_data)
        return url, path

    def refresh_sw_library_status(self, status_text=None):
        """Update the dashboard line describing the SolidWorks library repository."""
        if not hasattr(self, "lbl_sw_library"):
            return
        if status_text:
            self._sw_library_status_text = status_text

        url, path = self._sw_library_settings()
        if not url or not path:
            self.lbl_sw_library.config(
                text="📚 SolidWorks library: not configured (Config → Solidworks Repo URL).",
                fg="#9ca3af",
            )
            return

        cloned = os.path.isdir(os.path.join(path, ".git")) and os.path.exists(os.path.join(path, ".git", "HEAD"))
        state = (self._sw_library_status_text or "").strip()
        if not state:
            state = "clone ready" if cloned else "not cloned yet - cloned automatically on the next Sync"
        self.lbl_sw_library.config(
            text=f"📚 SolidWorks library: {path}  ({state})",
            fg="#1f2937" if cloned else "#b45309",
        )

    def sync_sw_library(self, force=False, min_interval=60, log=None):
        """Keep the SolidWorks templates/library repository up to date.

        Must be called from a background thread. Returns a short status string,
        None when the library repository is not configured, or a "skipped (...)"
        string when another sync is running or a recent sync is still fresh.
        """
        url, path = self._sw_library_settings()
        if not url or not path:
            return None

        # Safety: never run repository-mirroring commands on the CAD workspace itself.
        try:
            ws_norm = os.path.normcase(os.path.normpath(os.path.abspath(self.workspace_path)))
            lib_norm = os.path.normcase(os.path.normpath(os.path.abspath(path)))
            if lib_norm == ws_norm or ws_norm.startswith(lib_norm + os.sep):
                self.write_log(
                    "SolidWorks library path overlaps the project workspace. "
                    "Set a separate folder in Config to avoid touching the CAD repository.",
                    "warning",
                )
                return "skipped (library path overlaps the workspace)"
        except Exception:
            pass

        if not self._sw_library_sync_lock.acquire(blocking=False):
            return "skipped (already running)"
        try:
            if not force and (time.time() - self._last_sw_library_sync) < min_interval:
                return "skipped (synced recently)"

            emit = log or self.write_log
            service = SolidWorksLibraryService(url, path, self.config_path)
            status = service.sync(log=emit)
            if status == "not configured":
                return None

            self._last_sw_library_sync = time.time()
            self._sw_library_status_text = status
            emit(f"SolidWorks library ({path}): {status}", "success")
            return status
        finally:
            self._sw_library_sync_lock.release()

    @queue_during_bg_tasks
    def pull_sw_library(self):
        """'Pull Library' button: synchronise the SolidWorks library repository now."""
        url, path = self._sw_library_settings()
        if not url or not path:
            self.write_log(
                "SolidWorks library repository is not configured. Set the URL in Config first.",
                "warning",
            )
            return

        self.btn_sw_library_sync.config(text="Pulling...")
        self.btn_sw_library_sync.state(["disabled"])

        def run():
            self.increment_tasks()
            try:
                status = self.sync_sw_library(force=True)
                if status and status.startswith("skipped"):
                    self.write_log(
                        f"SolidWorks library sync {status[len('skipped '):]}.",
                        "warning",
                    )

                def on_done():
                    self.btn_sw_library_sync.config(text="Pull Library")
                    self.btn_sw_library_sync.state(["!disabled"])
                    self.refresh_sw_library_status()
                self.task_queue.put(('callback', None, on_done))
            except Exception as e:
                def on_fail():
                    self.btn_sw_library_sync.config(text="Pull Library")
                    self.btn_sw_library_sync.state(["!disabled"])
                self.task_queue.put(('error', f"SolidWorks library sync failed:\n{e}", on_fail))
            finally:
                self.decrement_tasks()

        threading.Thread(target=run, daemon=True).start()

    def _auto_sync_sw_library_worker(self):
        """Background worker for the library-only automatic sync."""
        try:
            self.sync_sw_library(force=False, min_interval=60)
        except Exception as e:
            self.write_log(f"SolidWorks library auto sync failed: {e}", "warning")
        finally:
            self.task_queue.put(('callback', None, self.refresh_sw_library_status))

    def on_auto_sync_changed(self):
        val = self.auto_sync_var.get()
        config_path = self.config_path
        config_data = {}
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config_data = json.load(f)
            except Exception:
                pass
        config_data["auto_sync"] = val
        try:
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(config_data, f, indent=4, ensure_ascii=False)
            self.write_log(f"Auto Sync set to {'ON' if val else 'OFF'}", "info")
        except Exception as e:
            self.write_log(f"Failed to save auto sync state: {e}", "error")
            return

        # Turning Sync ON should immediately bring the SolidWorks library (and the
        # workspace) up to date instead of waiting for the next app start.
        if val:
            self.after(100, self.trigger_auto_sync_if_enabled)

    def on_auto_backup_conflicts_changed(self):
        val = self.auto_backup_conflicts_var.get()
        config_path = self.config_path
        config_data = {}
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config_data = json.load(f)
            except Exception:
                pass
        config_data["auto_backup_conflicts"] = val
        try:
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(config_data, f, indent=4, ensure_ascii=False)
            self.write_log(f"Auto Backup Conflicts set to {'ON' if val else 'OFF'}", "info")
        except Exception as e:
            self.write_log(f"Failed to save auto backup conflicts state: {e}", "error")

    def on_auto_lock_changed(self):
        val = self.auto_lock_var.get()
        config_path = self.config_path
        config_data = {}
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config_data = json.load(f)
            except Exception:
                pass
        config_data["auto_lock"] = val
        try:
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(config_data, f, indent=4, ensure_ascii=False)
            self.write_log(f"Auto Lock set to {'ON' if val else 'OFF'}", "info")
        except Exception as e:
            self.write_log(f"Failed to save auto lock state: {e}", "error")

    def trigger_auto_sync_if_enabled(self):
        if not self.auto_sync_var.get():
            return
        if not self.git_service or not self.git_service.is_git_repo():
            # The workspace itself is not a Git repository, but the separate
            # SolidWorks templates/library repository can still be kept current.
            url, _path = self._sw_library_settings()
            if url:
                threading.Thread(target=self._auto_sync_sw_library_worker, daemon=True).start()
            return
        if self.btn_sync.instate(['disabled']):
            return

        self.write_log("🤖 Auto Sync triggered...", "info")
        self.sync_repository(on_success_callback=lambda: self.merge_main_branch(confirm=False), silent=True)

    @queue_during_bg_tasks
    def clone_repository(self):
        remote_url = self.ent_remote_url.get().strip()
        if not remote_url:
            self.write_log("Please enter a Remote Server URL to clone.", "warning")
            return
            
        # Parse repository name from remote URL
        import re
        repo_name = ""
        url_clean = remote_url
        if url_clean.endswith("/"):
            url_clean = url_clean[:-1]
        if url_clean.endswith(".git"):
            url_clean = url_clean[:-4]
        parts = re.split(r'[/\\]', url_clean)
        if parts:
            last_part = parts[-1]
            if ":" in last_part:
                last_part = last_part.split(":")[-1]
            repo_name = last_part
            
        if not repo_name:
            self.write_log("Could not parse repository name from Remote Server URL.", "error")
            return
            
        # Get default_local_path from config.json
        config_data = self.load_config_data()
        config_ws = config_data.get("default_local_path", "")
        if not config_ws:
            config_ws = self.workspace_path
            
        # Discard the existing Local Path and construct a new one: default_local_path \ repo_name
        local_dir = os.path.normpath(os.path.join(config_ws, repo_name))
        
        self.ent_local_dir.delete(0, tk.END)
        self.ent_local_dir.insert(0, local_dir)
        self.write_log(f"Set local clone path: {local_dir}", "info")
                
        # Check if the repository already exists at the local path
        temp_service = GitService(local_dir, self.config_path)
        if temp_service.is_git_repo():
            messagebox.showerror(
                "Repository Exists",
                "The repository already exists at the local path."
            )
            self.write_log(f"Clone aborted: Repository already exists at '{local_dir}'.", "warning")
            return
            
        # Confirm with user
        ans = messagebox.askyesno(
            "Confirm Clone",
            f"Are you sure you want to clone repository:\n'{remote_url}'\n\ninto local path:\n'{local_dir}'?"
        )
        if not ans:
            return
            
        self.btn_clone.config(text="Cloning...")
        self.btn_clone.state(["disabled"])
        self.write_log(f"Starting cloning process from {remote_url}...", "info")
        
        github_token = config_data.get("git_token", "") or config_data.get("github_token", "")
        github_token = github_token.strip()
        
        provider = detect_provider(remote_url, config_data)
        
        authenticated_url = remote_url
        cred_host = provider.get_credential_host(remote_url)
        if github_token and cred_host:
            if remote_url.startswith("https://"):
                authenticated_url = remote_url.replace("https://", f"https://x-access-token:{github_token}@", 1)
            elif remote_url.startswith("http://"):
                authenticated_url = remote_url.replace("http://", f"http://x-access-token:{github_token}@", 1)
                
        def redact_token(text):
            if github_token and len(github_token) >= 8:
                return text.replace(github_token, "***")
            return text

        orig_workspace_path = self.workspace_path
        orig_git_service = self.git_service
        
        def run():
            self.increment_tasks()
            try:
                try:
                    res = temp_service.clone_repository(authenticated_url)
                    clean_res = redact_token(res)
                    
                    try:
                        username = getattr(self, 'resolved_username', None)
                        if not username and github_token:
                            try:
                                username = provider.get_username(github_token)
                                if username:
                                    username = username.strip().replace(" ", "-").lower()
                                    self.resolved_username = username
                            except Exception:
                                pass
                        if username:
                            temp_service.optimize_credential_helper(username)
                            self.write_log(f"Configured Git Credential Manager for user '{username}'.", "success")
                    except Exception as oe:
                        self.write_log(f"Warning: Failed to optimize credential helper after clone: {oe}", "warning")
                    
                    def on_success():
                        self.workspace_path = local_dir
                        self.git_service = temp_service
                        self.save_workspace_to_config(local_dir)
                        self.load_commit_messages()
                        self.refresh_dashboard()
                        self.refresh_file_list()
                        self.refresh_history()
                        self.write_log(f"Clone completed successfully and workspace updated to: {local_dir}", "success")
                        self.trigger_auto_sync_if_enabled()
                        
                    self.task_queue.put(('success', f"Clone complete successfully!\n{clean_res}", on_success))
                except Exception as e:
                    clean_err = redact_token(str(e))
                    def on_failure():
                        self.workspace_path = orig_workspace_path
                        self.git_service = orig_git_service
                        self.load_commit_messages()
                        self.refresh_dashboard()
                        
                    self.task_queue.put(('error', f"Clone failed:\n{clean_err}", on_failure))
            finally:
                self.decrement_tasks()
                # Restore button text
                def restore_btn():
                    self.btn_clone.config(text="Clone")
                self.task_queue.put(('callback', None, restore_btn))
                
        threading.Thread(target=run, daemon=True).start()

    @queue_during_bg_tasks
    def merge_main_branch(self, confirm=True):
        """Merges the default branch into the current branch."""
        current = self.git_service.get_current_branch()
        if not current:
            self.write_log("Cannot determine the current branch.", "warning")
            return
        default = self.git_service.detect_default_branch()
        if current == default:
            self.write_log(f"The current branch is '{current}'. Cannot merge default branch into itself.", "info")
            return

        # Verify the detected default branch exists locally (origin fallback runs in worker thread)
        try:
            branches = [b.name for b in self.git_service.repo.branches]
        except Exception:
            branches = []
        source = default if default in branches else None
        need_origin_default = source is None
        if need_origin_default:
            source = default

        if confirm:
            ans = messagebox.askyesno(
                "Confirm Merge",
                f"Are you sure you want to merge branch '{source}' into current branch '{current}'?"
            )
            if not ans:
                return

        self.btn_merge.state(["disabled"])

        def run():
            self.increment_tasks()
            try:
                try:
                    # --- Fetch remote to get up-to-date remote branch info ---
                    try:
                        self.git_service._run_lfs_cmd(["git", "fetch", "origin"])
                        # Keep local default branch ref synchronized with origin/<source> before merging
                        try:
                            self.git_service._run_lfs_cmd(["git", "branch", "-f", source, f"origin/{source}"])
                        except Exception:
                            if need_origin_default:
                                self.write_log("Local 'main' or 'master' branch does not exist.", "error")
                                return
                    except Exception as fetch_e:
                        if need_origin_default and not self.git_service.get_branch_tip_commit(source):
                            self.write_log("Local 'main' or 'master' branch does not exist.", "error")
                            return
                        self.write_log(f"Remote fetch failed ({fetch_e}). Proceeding with local data...", "warning")

                    # --- Version comparison: skip merge if current branch already contains remote source ---
                    try:
                        remote_source_hash = self.git_service.get_branch_tip_commit(f"origin/{source}")
                        local_source_hash = self.git_service.get_branch_tip_commit(source)
                        current_hash = self.git_service.get_branch_tip_commit(current)

                        # Determine which hash to compare against (prefer remote)
                        compare_hash = remote_source_hash if remote_source_hash else local_source_hash

                        if compare_hash and current_hash and compare_hash == current_hash:
                            # current branch tip == source tip: already merged or identical
                            self.write_log(
                                f"Current branch '{current}' is already at the same commit as '{source}' "
                                f"({compare_hash[:7]}). Merge skipped.",
                                "info"
                            )
                            self.task_queue.put(('callback', None, self.refresh_dashboard))
                            return

                        if compare_hash:
                            # Check if current branch already contains the tip of source
                            try:
                                out = self.git_service._run_lfs_cmd(
                                    ["git", "merge-base", "--is-ancestor", compare_hash, current]
                                )
                                # If the above does not raise, source tip is already an ancestor of current
                                self.write_log(
                                    f"Branch '{source}' ({compare_hash[:7]}) is already fully merged into "
                                    f"'{current}'. Merge skipped.",
                                    "info"
                                )
                                self.task_queue.put(('callback', None, self.refresh_dashboard))
                                return
                            except Exception:
                                pass  # Not yet merged — proceed normally
                    except Exception as ver_e:
                        self.write_log(f"Version comparison skipped ({ver_e}). Proceeding with merge...", "info")
                    # ---------------------------------------------------------

                    conflicted_files = self.git_service.check_merge_conflicts(source)
                    if conflicted_files:
                        self.write_log(f"Conflicts pre-detected in {len(conflicted_files)} files! Showing resolution dialog...", "warning")
                        resolutions = self.prompt_multi_conflict_resolution(
                            conflicted_files,
                            ours_branch=current,
                            theirs_branch=source,
                            is_pull=False
                        )
                        if resolutions is None:
                            self.write_log("Merge cancelled by user.", "warning")
                            return
                        
                        self.write_log(f"Merging {source} branch with resolutions...", "info")
                        self.git_service.merge_branch_with_resolutions(source, resolutions)
                        result = "Merge completed with resolutions."
                    else:
                        self.write_log("No conflicts detected. Performing standard merge...", "info")
                        try:
                            result = self.git_service.merge_branch(source)
                        except MergeConflictError as mce:
                            self.write_log("Merge conflict occurred during merge. Showing resolution dialog...", "warning")
                            resolutions = self.prompt_multi_conflict_resolution(
                                mce.conflicted_files,
                                ours_branch=current,
                                theirs_branch=source,
                                is_pull=False
                            )
                            if resolutions is None:
                                self.write_log("Merge cancelled by user. Aborting merge...", "warning")
                                self.git_service.abort_merge()
                                return
                            
                            self.write_log("Applying resolutions to complete merge...", "info")
                            self.git_service.resolve_conflicts_and_commit(source, resolutions)
                            result = "Merge completed with resolutions."
                    
                    # 1. Push current branch to remote
                    push_msg = ""
                    remote_url = self.git_service.get_remote_url()
                    if remote_url and current:
                        self.write_log(f"Pushing merged branch '{current}' to remote...", "info")
                        try:
                            self.git_service._run_lfs_cmd(["git", "push", "-u", "origin", current])
                            push_msg = f"\n\nSuccessfully pushed branch '{current}' to remote."
                        except Exception as pe:
                            push_msg = f"\n\nWarning: Push failed:\n{pe}"
                            
                    # 2. Return to the original branch state (ensure checkout)
                    try:
                        self.git_service.switch_branch(current, force=False)
                    except Exception as se:
                        print(f"Failed to switch back to original branch '{current}': {se}")

                    self.task_queue.put(('success', f"Merge complete:\n{result}{push_msg}", self.refresh_dashboard))
                except Exception as e:
                    self.task_queue.put(('error', f"Merge failed:\n{e}", None))
            finally:
                self.decrement_tasks()

        threading.Thread(target=run, daemon=True).start()

    @queue_during_bg_tasks
    def open_readme(self):
        """Opens the README.md in Windows text editor, copying from template if it doesn't exist."""
        readme_path = os.path.join(self.workspace_path, "README.md")
        if not os.path.exists(readme_path):
            readme_path = os.path.join(self.workspace_path, "readme.md")
            if not os.path.exists(readme_path):
                readme_path = os.path.join(self.workspace_path, "README.MD")
                
        if not os.path.exists(readme_path):
            script_dir = os.path.dirname(os.path.abspath(__file__))
            template_readme = os.path.join(script_dir, "template", "README.md")
            if os.path.exists(template_readme):
                import shutil
                try:
                    target_path = os.path.join(self.workspace_path, "README.md")
                    shutil.copy2(template_readme, target_path)
                    self.write_log("Created README.md in workspace from template file.", "success")
                    readme_path = target_path
                except Exception as copy_err:
                    self.write_log(f"Failed to copy template README.md to workspace: {copy_err}", "error")
            else:
                self.write_log("README.md template file not found in template directory.", "warning")

        if os.path.exists(readme_path):
            def run_editor():
                self.increment_tasks()
                try:
                    import subprocess
                    self.write_log("Opened README.md in Windows Text Editor.", "success")
                    # Start notepad.exe and block until it is closed
                    subprocess.run(["notepad.exe", os.path.abspath(readme_path)])
                    self.write_log("README.md editing completed. Starting auto sync...", "info")
                    
                    # Git operations: add, commit, push
                    rel_readme = os.path.relpath(readme_path, self.workspace_path).replace("\\", "/")
                    
                    # 1. git add
                    self.git_service._run_lfs_cmd(["git", "add", rel_readme])
                    
                    # 2. check diff to see if there are changes
                    try:
                        self.git_service._run_lfs_cmd(["git", "diff", "--cached", "--quiet", rel_readme])
                        has_changes = False
                    except Exception:
                        has_changes = True
                        
                    if not has_changes:
                        self.write_log("No changes detected in README.md. Auto sync skipped.", "info")
                        return
                    
                    # 3. git commit
                    import git
                    name = "SolidWorks Designer"
                    email = "designer@example.com"
                    try:
                        reader = self.git_service.repo.config_reader()
                        name = reader.get_value("user", "name", default="SolidWorks Designer")
                        email = reader.get_value("user", "email", default="designer@example.com")
                    except Exception:
                        pass
                    author = git.Actor(name, email)
                    
                    import git.exc
                    try:
                        self.git_service.repo.index.commit("Update README.md", author=author, committer=author)
                        self.write_log("Saved README.md changes locally.", "success")
                    except git.exc.HookExecutionError as e:
                        if "post-commit" in str(e):
                            self.write_log("Saved README.md changes locally (post-commit hook failed/ignored).", "warning")
                        else:
                            raise
                    
                    # 4. git push (if remote is configured)
                    remote_url = self.git_service.get_remote_url()
                    branch = self.git_service.get_current_branch()
                    if remote_url and branch:
                        self.write_log("Pushing README.md changes to remote server...", "info")
                        self.git_service._run_lfs_cmd(["git", "push", "origin", branch])
                        self.write_log("Successfully synchronized README.md to remote server.", "success")
                    else:
                        self.write_log("README.md committed locally (no remote configured or detached HEAD).", "info")
                        
                    # Refresh views on main thread
                    self.task_queue.put(('callback', None, self.refresh_dashboard))
                    self.task_queue.put(('callback', None, self.refresh_file_list))
                    self.task_queue.put(('callback', None, self.refresh_history))
                except Exception as e:
                    self.write_log(f"README.md auto sync failed: {e}", "error")
                finally:
                    self.decrement_tasks()
                    
            threading.Thread(target=run_editor, daemon=True).start()
        else:
            self.write_log("README.md not found in the current workspace.", "warning")
            messagebox.showinfo("README.md Not Found", "README.md file does not exist in the current workspace.")

    @queue_during_bg_tasks
    def open_workspace_in_explorer(self):
        """Opens the selected path filter directory (or workspace root if 'All Files') in Windows Explorer."""
        selected = self.cb_path_filter.get()
        if selected and selected != "All Files":
            target_path = os.path.join(self.workspace_path, selected)
        else:
            target_path = self.workspace_path
        if os.path.exists(target_path):
            import subprocess
            try:
                subprocess.Popen(["explorer", os.path.abspath(target_path)])
                self.write_log(f"Opened folder in Explorer: {target_path}", "success")
            except Exception as e:
                self.write_log(f"Failed to open folder in Explorer: {e}", "error")
        else:
            self.write_log(f"Path does not exist: {target_path}", "error")

    @queue_during_bg_tasks
    def change_workspace(self):
        typed_path = self.ent_local_dir.get().strip()
        
        if typed_path and os.path.isdir(typed_path):
            initial_dir = typed_path
        else:
            initial_dir = self.workspace_path
            # Reset entry text since the typed path was invalid
            self.ent_local_dir.delete(0, tk.END)
            self.ent_local_dir.insert(0, os.path.normpath(self.workspace_path))
            
        dir_path = filedialog.askdirectory(initialdir=initial_dir, title="Select Project Folder")
        if dir_path:
            self.workspace_path = os.path.normpath(dir_path)
            self.git_service = GitService(self.workspace_path, self.config_path)
            if hasattr(self, "bg_diff_worker"):
                self.bg_diff_worker.clear_queue()
            
            # Save workspace path to config.json
            self.save_workspace_to_config(self.workspace_path)
            
            # Reload commit templates for the new workspace
            self.load_commit_messages()
            
            self.refresh_dashboard()
            self.refresh_file_list()
            self.refresh_history()
            self.write_log(f"Switched project workspace to: {self.workspace_path}", "success")
            self.trigger_auto_sync_if_enabled()
        else:
            # If user cancelled, ensure the entry has the current valid workspace path
            self.ent_local_dir.delete(0, tk.END)
            self.ent_local_dir.insert(0, os.path.normpath(self.workspace_path))

    def save_workspace_to_config(self, path):
        config_path = self.config_path
        config = {}
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
            except Exception:
                pass
        config["workspace_path"] = path
        try:
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(config, f, indent=4, ensure_ascii=False)
        except Exception as e:
            print(f"Error saving workspace path to config.json: {e}")


    def get_selected_file_abs_paths(self):
        selected_items = self.tree.selection()
        if not selected_items:
            return []
        file_abs_paths = []
        for item in selected_items:
            values = self.tree.item(item, 'values')
            if values:
                file_rel_path = values[0].replace("\\", "/")
                file_abs_paths.append(os.path.join(self.workspace_path, file_rel_path))
        return file_abs_paths

    def load_edrawings_path(self):
        config_path = self.config_path
        default_path = "C:\\Program Files\\SOLIDWORKS Corp\\eDrawings\\eDrawings.exe"
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                    return config.get("edrawings_path", default_path)
            except Exception:
                return default_path
        return default_path

    def load_imagemagick_path(self):
        config_path = self.config_path
        default_path = "C:\\Users\\dhkima\\scoop\\shims\\compare.exe"
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                    return config.get("imagemagick_path", default_path)
            except Exception:
                return default_path
        return default_path

    def load_solidworks_path(self):
        config_path = self.config_path
        default_path = "C:\\Program Files\\SOLIDWORKS Corp\\SOLIDWORKS\\SLDWORKS.exe"
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                    value = config.get("solidworks_path", default_path)
                    return str(value) if value else default_path
            except Exception:
                return default_path
        return default_path
    def open_external_viewer(self):
        files = self.get_selected_file_abs_paths()
        if not files:
            self.write_log("Please select at least one SolidWorks file first.", "warning")
            return
            
        path = self.load_edrawings_path()
        if os.path.exists(path):
            errors = []
            import subprocess
            for file in files:
                try:
                    subprocess.Popen([path, os.path.abspath(file)])
                except Exception as e:
                    errors.append(f"Failed to open {os.path.basename(file)}: {e}")
            if errors:
                self.write_log("\n".join(errors), "error")
        else:
            self.write_log(f"eDrawings executable not found at path: {path}. Please check config.json.", "error")

    def show_diff_popup(self):
        selected_items = self.tree.selection()
        if len(selected_items) != 1:
            return
        values = self.tree.item(selected_items[0], 'values')
        if not values:
            return
        file_rel_path = values[0].replace("\\", "/")
        FileCommitHistoryDialog(self, file_rel_path)

    @queue_during_bg_tasks
    def generate_bom_action(self):
        if getattr(self, 'is_bom_running', False):
            self.write_log("⚠️ BOM extraction is already in progress.", "warning")
            return

        selected_items = self.tree.selection()
        if not selected_items:
            self.write_log("⚠️ Select a SolidWorks Assembly (.sldasm) file first.", "warning")
            return
        values = self.tree.item(selected_items[0], 'values')
        if not values:
            return
        filepath = values[0].replace("\\", "/")
        ext = os.path.splitext(filepath)[1].lower()
        if ext != '.sldasm':
            self.write_log("⚠️ BOM generation is only supported for SolidWorks Assembly (.sldasm) files.", "warning")
            return

        full_path = os.path.join(self.workspace_path, filepath)

        # Query SolidWorks live state & configurations in a background thread so the UI stays
        # responsive while SolidWorks settles or loads large assemblies.
        self.is_bom_running = True
        self._bom_holds_bg_pause = False
        self.increment_tasks()
        self.btn_bom.state(["disabled"])
        # Suppress background monitor auto-lock while configuration query opens the assembly as ReadOnly
        self.suppress_auto_lock = True
        self.write_log(f"ℹ️ Querying SolidWorks configurations for {os.path.basename(filepath)}...", "info")

        def run_config_query():
            handed_off = False
            try:
                # 1. Pause any active BackgroundDiffWorker COM extraction before touching SolidWorks
                if hasattr(self, "bg_diff_worker"):
                    self.bg_diff_worker.pause_and_wait(timeout=20.0)
                    self._bom_holds_bg_pause = True

                # 2. Query live SolidWorks running status & ALL currently open documents (avoid stale last_open_files)
                was_running_before = False
                open_before_abs = []
                try:
                    import pythoncom
                    import win32com.client
                    import win32com.client.dynamic
                    pythoncom.CoInitialize()
                    try:
                        raw_obj = win32com.client.GetActiveObject("SldWorks.Application")
                        if raw_obj:
                            was_running_before = True
                            sw_live = win32com.client.dynamic.Dispatch(raw_obj)
                            val_docs = getattr(sw_live, "GetDocuments", None)
                            live_docs = val_docs() if callable(val_docs) else val_docs
                            if live_docs:
                                seen_open = set()
                                for d in live_docs:
                                    try:
                                        pv = getattr(d, "GetPathName", None)
                                        dp = pv() if callable(pv) else pv
                                        if dp and str(dp).strip():
                                            norm_dp = os.path.normpath(str(dp).strip()).lower()
                                            if norm_dp not in seen_open:
                                                seen_open.add(norm_dp)
                                                open_before_abs.append(norm_dp)
                                    except Exception:
                                        pass
                    finally:
                        pythoncom.CoUninitialize()
                except Exception:
                    pass

                self.was_sw_running_before_bom = was_running_before
                self.sw_open_before_bom = ",".join(open_before_abs)

                # 3. Query assembly configurations
                config_names = self._query_sw_configurations(full_path)

                def after_query():
                    self._finish_bom_config_query(full_path, filepath, config_names)

                handed_off = True
                self.decrement_tasks()
                self.task_queue.put(('log', (f"ℹ️ Configuration query finished: {len(config_names)} configuration(s) found.", "info"), after_query))
            except Exception as e:
                self.task_queue.put(('error', f"❌ BOM configuration query failed: {e}", None))
                self.decrement_tasks()
            finally:
                if not handed_off:
                    self.is_bom_running = False
                    self.suppress_auto_lock = False
                    if getattr(self, "_bom_holds_bg_pause", False):
                        self._bom_holds_bg_pause = False
                        if hasattr(self, "bg_diff_worker"):
                            self.bg_diff_worker.resume()

        threading.Thread(target=run_config_query, daemon=True).start()

    def _query_sw_configurations(self, full_path):
        """Runs the SolidWorks configuration query subprocess (blocking; call from a worker thread)."""
        config_names = []
        try:
            import json
            import sys
            import subprocess
            
            target_path_fs = os.path.normpath(full_path).replace('\\', '/')

            # Use the executable configured in config.json instead of a hardcoded path.
            sldworks_exe = self.load_solidworks_path()
            try:
                sldworks_exe = os.path.abspath(os.path.expandvars(sldworks_exe))
            except Exception:
                pass
            
            py_code = """
import win32com.client
import win32com.client.dynamic
import pythoncom
import json
import sys
import os
import time

def get_sw_app():
    # Try active object
    try:
        raw_obj = win32com.client.GetActiveObject("SldWorks.Application")
        return win32com.client.dynamic.Dispatch(raw_obj)
    except:
        pass
    # Try GetObject
    try:
        raw_obj = win32com.client.GetObject(Class="SldWorks.Application")
        return win32com.client.dynamic.Dispatch(raw_obj)
    except:
        pass
    # Try launching
    sldworks_exe = __SOLIDWORKS_EXE__
    if os.path.exists(sldworks_exe):
        import subprocess
        subprocess.Popen([sldworks_exe])
        poll_timeout = 20.0
        poll_start = time.time()
        while time.time() - poll_start < poll_timeout:
            try:
                raw_obj = win32com.client.GetActiveObject("SldWorks.Application")
                return win32com.client.dynamic.Dispatch(raw_obj)
            except:
                time.sleep(0.5)
    return None

try:
    pythoncom.CoInitialize()
    sw_app = get_sw_app()
    if not sw_app:
        print(json.dumps([]))
        sys.exit(0)
        
    path = __TARGET_PATH__
    config_names = []
    already_open_paths = set()
    
    # 1. Try to check open documents first
    try:
        val_docs = getattr(sw_app, 'GetDocuments', None)
        open_docs = val_docs() if callable(val_docs) else val_docs
        if open_docs:
            for d in open_docs:
                try:
                    path_val = getattr(d, 'GetPathName', None)
                    d_path = path_val() if callable(path_val) else path_val
                    if d_path:
                        already_open_paths.add(os.path.normpath(d_path).lower())
                    else:
                        t_val = getattr(d, 'GetTitle', None)
                        t = t_val() if callable(t_val) else t_val
                        if t:
                            already_open_paths.add(t.lower())
                            
                    if d_path and os.path.normpath(d_path).lower() == os.path.normpath(path).lower():
                        cfg_val = getattr(d, 'GetConfigurationNames', None)
                        cfg_list = cfg_val() if callable(cfg_val) else cfg_val
                        if cfg_list:
                            config_names = list(cfg_list)
                except:
                    pass
    except:
        pass
        
    # 2. Try ISldWorks::GetConfigurationNames(path) header query without opening the assembly
    if not config_names:
        try:
            cfg_fn = getattr(sw_app, 'GetConfigurationNames', None)
            if cfg_fn:
                cfg_list = cfg_fn(path) if callable(cfg_fn) else None
                if cfg_list:
                    config_names = list(cfg_list)
        except:
            pass

    # 3. If still not found, open silently and read-only to query
    if not config_names:
        opened_temp = False
        model = None
        try:
            error = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            warning = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            # doc_type = 2 (swDocASSEMBLY), options = 1 | 2 | 32
            #   1  = swOpenDocOptions_Silent
            #   2  = swOpenDocOptions_ReadOnly
            #   32 = swOpenDocOptions_AutoMissingConfig
            model = sw_app.OpenDoc6(path, 2, 1 | 2 | 32, "", error, warning)
            if model:
                opened_temp = True
                cfg_val = getattr(model, 'GetConfigurationNames', None)
                cfg_list = cfg_val() if callable(cfg_val) else cfg_val
                if cfg_list:
                    config_names = list(cfg_list)
        except Exception as open_err:
            pass
        finally:
            model = None
            import gc
            gc.collect()
            try:
                pythoncom.CoCollectFreeUnusedLibraries()
            except:
                pass
                
            # Keep the assembly and its components open so they remain loaded
            # for the subsequent BOM extraction run.
            pass
            
    print(json.dumps(config_names))
except Exception as e:
    print(json.dumps([]))
finally:
    try:
        pythoncom.CoUninitialize()
    except:
        pass
""".replace("__TARGET_PATH__", repr(target_path_fs)).replace("__SOLIDWORKS_EXE__", repr(sldworks_exe))
            # Run the query using the current python interpreter without opening a shell window
            creation_flags = 0
            if sys.platform == 'win32':
                creation_flags = subprocess.CREATE_NO_WINDOW
                
            res = subprocess.run(
                [sys.executable, '-c', py_code],
                capture_output=True,
                text=True,
                creationflags=creation_flags,
                timeout=600.0
            )
            
            if res.returncode == 0:
                output_str = res.stdout.strip()
                if output_str:
                    config_names = json.loads(output_str)
        except Exception as e:
            self.task_queue.put(('log', (f"⚠️ Warning: Failed to query SolidWorks configurations: {e}", "warning"), None))

        return config_names

    def _finish_bom_config_query(self, full_path, filepath, config_names):
        """UI-thread continuation after the SolidWorks configuration query finishes."""
        if len(config_names) >= 2:
            # Create modal select dialog
            dialog = tk.Toplevel(self)
            dialog.title("Select Configuration")
            dialog.geometry("380x160")
            dialog.resizable(False, False)
            dialog.configure(bg="#f3f4f6")
            dialog.transient(self)
            dialog.grab_set()

            # Center the dialog
            dialog.update_idletasks()
            width = dialog.winfo_width()
            height = dialog.winfo_height()
            x = (dialog.winfo_screenwidth() // 2) - (width // 2)
            y = (dialog.winfo_screenheight() // 2) - (height // 2)
            dialog.geometry(f"+{x}+{y}")

            lbl = tk.Label(dialog, text="Select Configuration for BOM extraction:", bg="#f3f4f6", fg="#1f2937", font="TkDefaultFont")
            lbl.pack(pady=(15, 5))

            selected_config = tk.StringVar(value=config_names[0])
            cb = ttk.Combobox(dialog, textvariable=selected_config, values=config_names, state="readonly", width=30)
            cb.pack(pady=5)
            cb.set(config_names[0])

            def on_ok():
                dialog.destroy()
                self.start_bom_runner_process(full_path, filepath, selected_config.get())

            def on_cancel():
                self.is_bom_running = False
                self.suppress_auto_lock = False
                if getattr(self, "_bom_holds_bg_pause", False):
                    self._bom_holds_bg_pause = False
                    if hasattr(self, "bg_diff_worker"):
                        self.bg_diff_worker.resume()
                dialog.destroy()
                self.write_log("ℹ️ BOM extraction cancelled by user.", "info")

            dialog.protocol("WM_DELETE_WINDOW", on_cancel)

            btn_frm = ttk.Frame(dialog)
            btn_frm.pack(pady=15)

            btn_ok = ttk.Button(btn_frm, text="OK", command=on_ok, width=10)
            btn_ok.pack(side="left", padx=10)

            btn_cancel = ttk.Button(btn_frm, text="Cancel", command=on_cancel, width=10)
            btn_cancel.pack(side="left", padx=10)
        else:
            # Proceed directly if 0 or 1 configuration is found
            self.start_bom_runner_process(full_path, filepath, None)

    def start_bom_runner_process(self, full_path, filepath, config_name):
        # Start task in UI
        self.increment_tasks()
        self.btn_bom.state(["disabled"]) # Disable during task execution
        # Suppress the background monitor's automatic LFS Lock attempts so they do not
        # interfere while the BOM runner opens files in SolidWorks as ReadOnly.
        self.suppress_auto_lock = True
        msg_suffix = f" (Config: {config_name})" if config_name else ""
        self.write_log(f"🚀 Starting BOM extraction for {os.path.basename(filepath)}{msg_suffix}...", "info")

        # Resolve the SolidWorks executable from config.json for the BOM subprocess.
        sldworks_exe = self.load_solidworks_path()
        try:
            sldworks_exe = os.path.abspath(os.path.expandvars(sldworks_exe))
        except Exception:
            pass

        def run_bom():
            try:
                import sys
                import subprocess
                import os
                
                script_dir = os.path.dirname(os.path.abspath(__file__))
                runner_path = os.path.join(script_dir, "sw_bom_runner.py")
                
                env_vars = os.environ.copy()
                env_vars["PYTHONIOENCODING"] = "utf-8"
                env_vars["GIT4SW_SOLIDWORKS_PATH"] = sldworks_exe
                
                cmd = [sys.executable, "-u", runner_path, full_path]
                if config_name:
                    cmd.extend(["--config", config_name])
                if hasattr(self, 'was_sw_running_before_bom'):
                    running_str = "true" if self.was_sw_running_before_bom else "false"
                    cmd.extend(["--was-running", running_str])
                if hasattr(self, 'sw_open_before_bom') and self.sw_open_before_bom:
                    cmd.extend(["--open-before", self.sw_open_before_bom])
                cmd.extend(["--solidworks-path", sldworks_exe])
                
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    encoding="utf-8",
                    errors="replace",
                    env=env_vars
                )
                
                # Read stdout line by line and print to log/console
                for line in proc.stdout:
                    clean_line = line.strip()
                    if clean_line:
                        print(f"[BOM Runner] {clean_line}")
                        if clean_line.startswith("Error:") or clean_line.startswith("❌"):
                            self.task_queue.put(('log', (f"⚠️ {clean_line}", "warning"), None))
                        elif clean_line.startswith("Warning:"):
                            self.task_queue.put(('log', (f"⚠️ {clean_line}", "warning"), None))
                        elif any(kw in clean_line for kw in ["Opening document", "Traversing", "Traversal complete",
                                                              "Saving to Excel", "BOM Tree and Partlist",
                                                              "Closing documents", "BOM cleanup",
                                                              "Closing newly", "Closed via",
                                                              "BOM cleanup verified", "BOM cleanup OK",
                                                              "pre-existing", "Starting BOM"]):
                            self.task_queue.put(('log', (f"ℹ️ {clean_line}", "info"), None))
                
                proc.wait()
                returncode = proc.returncode
                
                if returncode == 0:
                    base_name = os.path.splitext(os.path.basename(filepath))[0]
                    config_suffix = f"__{config_name}" if config_name else ""
                    self.task_queue.put(('success', f"✅ BOM Tree and Partlist successfully saved for '{base_name}{config_suffix}' in 2D/BOM/ folder.", None))
                else:
                    self.task_queue.put(('error', f"❌ BOM extraction failed with exit code {returncode}.", None))
            except Exception as e:
                self.task_queue.put(('error', f"❌ Failed to run BOM extraction: {e}", None))
            finally:
                self.decrement_tasks()
                # Re-enable automatic Lock suppression and background diff worker after BOM runner exits
                self.is_bom_running = False
                self.suppress_auto_lock = False
                if getattr(self, "_bom_holds_bg_pause", False):
                    self._bom_holds_bg_pause = False
                    if hasattr(self, "bg_diff_worker"):
                        self.bg_diff_worker.resume()
                
        import threading
        threading.Thread(target=run_bom, daemon=True).start()

    def open_export_dialog(self):
        self._export_active_files = None
        # Create toplevel popup
        pop = tk.Toplevel(self)
        pop.title("Solidworks EXPORT")
        pop.geometry("420x460")
        pop.resizable(False, False)
        
        # Apply window background color matching main GUI
        pop.configure(bg="#f3f4f6")
        
        # Center the window relative to self
        pop.transient(self)
        pop.grab_set()
        
        # Format label frame using standard tk.LabelFrame to perfectly match the bg color
        lf = tk.LabelFrame(pop, text="Export Format (Multiple Selection)", bg="#f3f4f6", fg="#059669", font="TkDefaultFont", relief="groove")
        lf.pack(fill="x", padx=20, pady=(10, 5))
        
        # Checkbuttons for multiple selection with bg alignment
        pdf_var = tk.BooleanVar(value=True)
        dxf_var = tk.BooleanVar(value=False)
        step_var = tk.BooleanVar(value=False)
        step_asm_var = tk.BooleanVar(value=False)
        
        cb_pdf = tk.Checkbutton(lf, text="PDF (.slddrw)", variable=pdf_var, bg="#f3f4f6", activebackground="#f3f4f6", selectcolor="#ffffff", fg="#1f2937", font="TkDefaultFont")
        cb_pdf.pack(anchor="w", padx=15, pady=2)
        
        cb_dxf = tk.Checkbutton(lf, text="DXF (.slddrw)", variable=dxf_var, bg="#f3f4f6", activebackground="#f3f4f6", selectcolor="#ffffff", fg="#1f2937", font="TkDefaultFont")
        cb_dxf.pack(anchor="w", padx=15, pady=2)
        
        cb_step = tk.Checkbutton(lf, text="STEP (.sldprt)", variable=step_var, bg="#f3f4f6", activebackground="#f3f4f6", selectcolor="#ffffff", fg="#1f2937", font="TkDefaultFont")
        cb_step.pack(anchor="w", padx=15, pady=2)
        
        cb_step_asm = tk.Checkbutton(lf, text="STEP_ASM (.sldasm)", variable=step_asm_var, bg="#f3f4f6", activebackground="#f3f4f6", selectcolor="#ffffff", fg="#1f2937", font="TkDefaultFont")
        cb_step_asm.pack(anchor="w", padx=15, pady=2)
        
        # Configuration Option Frame
        cfg_lf = tk.LabelFrame(pop, text="Configuration Option", bg="#f3f4f6", fg="#059669", font="TkDefaultFont", relief="groove")
        cfg_lf.pack(fill="x", padx=20, pady=(5, 5))
        
        every_cfg_var = tk.BooleanVar(value=True)
        rb_every = tk.Radiobutton(cfg_lf, text="Every Configurations (All)", variable=every_cfg_var, value=True, bg="#f3f4f6", activebackground="#f3f4f6", selectcolor="#ffffff", fg="#1f2937", font="TkDefaultFont")
        rb_every.pack(anchor="w", padx=15, pady=2)
        
        rb_active = tk.Radiobutton(cfg_lf, text="Active Configuration Only", variable=every_cfg_var, value=False, bg="#f3f4f6", activebackground="#f3f4f6", selectcolor="#ffffff", fg="#1f2937", font="TkDefaultFont")
        rb_active.pack(anchor="w", padx=15, pady=2)
        
        # Input Frame
        input_frm = ttk.Frame(pop, style="TFrame")
        input_frm.pack(fill="x", padx=20, pady=2)
        
        # PREFIX entry
        lbl_prefix = ttk.Label(input_frm, text="PREFIX:", style="TLabel", font="TkDefaultFont")
        lbl_prefix.pack(anchor="w", pady=(2, 1))
        ent_prefix = ttk.Entry(input_frm, font="TkDefaultFont")
        ent_prefix.pack(fill="x", pady=(0, 6))
        
        # OUTPUT_DIR entry
        lbl_out_dir = ttk.Label(input_frm, text="OUTPUT_DIR:", style="TLabel", font="TkDefaultFont")
        lbl_out_dir.pack(anchor="w", pady=(2, 1))
        ent_out_dir = ttk.Entry(input_frm, font="TkDefaultFont")
        ent_out_dir.pack(fill="x", pady=(0, 2))
        ent_out_dir.insert(0, "2D")
        
        def get_filtered_files_list():
            # Get current prefix and checked formats
            prefix_val = ent_prefix.get().strip()
            if prefix_val == "*" or prefix_val == "":
                prefix_val = ""
                
            formats = []
            if pdf_var.get(): formats.append("PDF")
            if dxf_var.get(): formats.append("DXF")
            if step_var.get(): formats.append("STEP")
            if step_asm_var.get(): formats.append("STEP_ASM")
            
            # Retrieve currently displayed files from the file table treeview
            visible_files = []
            for item in self.tree.get_children():
                vals = self.tree.item(item, 'values')
                if vals:
                    visible_files.append(vals[0].replace("\\", "/"))
            
            if not visible_files:
                return [], formats
                
            final_list = []
            
            for f_rel in visible_files:
                f_lower = f_rel.lower()
                base_name = os.path.basename(f_rel)
                
                # Check format requirements
                match = False
                if f_lower.endswith(".slddrw") and ("PDF" in formats or "DXF" in formats):
                    match = True
                elif f_lower.endswith(".sldprt") and "STEP" in formats:
                    match = True
                elif f_lower.endswith(".sldasm") and "STEP_ASM" in formats:
                    match = True
                    
                if match:
                    if prefix_val == "" or base_name.startswith(prefix_val):
                        final_list.append(f_rel)
                        
            return final_list, formats
        
        def start_action():
            filtered_files, formats = get_filtered_files_list()
            if getattr(self, "_export_active_files", None) is not None:
                filtered_files = [f for f in filtered_files if f in self._export_active_files]
            if not formats:
                # If neither format is selected, show error
                messagebox.showerror("Error", "Please select at least one format.")
                return
                
            if not filtered_files:
                messagebox.showwarning("Warning", "No matching files found to export.")
                return
                
            # Check if any of the target files are currently open in SolidWorks
            open_in_sw_targets = []
            for f_rel in filtered_files:
                f_rel_lower = f_rel.lower().replace("\\", "/")
                for open_f in self.last_open_files:
                    if open_f.lower().replace("\\", "/") == f_rel_lower:
                        open_in_sw_targets.append(f_rel)
                        break
                        
            if open_in_sw_targets:
                targets_str = "\n".join(open_in_sw_targets[:10])
                if len(open_in_sw_targets) > 10:
                    targets_str += f"\n... and {len(open_in_sw_targets) - 10} more files."
                    
                messagebox.showwarning(
                    "Solidworks File Open Alert",
                    f"The following target files are currently open in SolidWorks. "
                    f"Please close them in SolidWorks before exporting:\n\n{targets_str}"
                )
                return
                
            prefix_val = ent_prefix.get().strip()
            out_dir_val = ent_out_dir.get().strip()
            if not out_dir_val:
                out_dir_val = "2D"

            # Resolve the SolidWorks executable from config.json for the export subprocess.
            sldworks_exe = self.load_solidworks_path()
            try:
                sldworks_exe = os.path.abspath(os.path.expandvars(sldworks_exe))
            except Exception:
                pass
                
            # Create job dictionary
            job_data = {
                "workspace_path": self.workspace_path,
                "formats": formats,
                "prefix": prefix_val,
                "output_dir": out_dir_val,
                "every_configurations": every_cfg_var.get(),
                "solidworks_path": sldworks_exe,
                "files": filtered_files
            }
            
            # Temporary file path
            job_file_name = f"export_job_{int(time.time())}.json"
            job_path = os.path.join(self.workspace_path, job_file_name)
            
            try:
                with open(job_path, "w", encoding="utf-8") as f:
                    json.dump(job_data, f, indent=4)
            except Exception as io_err:
                messagebox.showerror("Error", f"Failed to create job configuration: {io_err}")
                return
                
            # Launch background runner process with progress tracking popup
            try:
                script_dir = os.path.dirname(os.path.abspath(__file__))
                runner_path = os.path.join(script_dir, "sw_export_runner.py")
                
                import subprocess
                import threading
                
                import os as os_env
                env_vars = os_env.environ.copy()
                env_vars["PYTHONIOENCODING"] = "utf-8"
                env_vars["GIT4SW_SOLIDWORKS_PATH"] = sldworks_exe
                
                # Suppress the background monitor's automatic LFS Lock attempts so they do not
                # interfere while the EXPORT runner opens files in SolidWorks as ReadOnly.
                self.suppress_auto_lock = True
                
                # Run subprocess capturing stdout and stderr
                proc = subprocess.Popen(
                    [sys.executable, "-u", runner_path, job_path],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1, # Line buffered
                    encoding="utf-8",
                    errors="replace",
                    env=env_vars
                )
                self.export_process = proc
                self.write_log(f"🚀 Started background export process (Formats: {formats}, Prefix: '{prefix_val}', OutDir: '{out_dir_val}').", "info")
                
                # Close the format selection window
                pop.destroy()
                
                # Create Progress Status Dialog
                progress_pop = tk.Toplevel(self)
                progress_pop.title("SolidWorks Exporting...")
                progress_pop.geometry("450x240")
                progress_pop.resizable(False, False)
                progress_pop.configure(bg="#f3f4f6")
                progress_pop.transient(self)
                progress_pop.grab_set() # Modal dialog to prevent interacting with main window
                
                # Title frame
                title_lbl = tk.Label(progress_pop, text="SolidWorks EXPORT Progress", font=("TkDefaultFont", 11, "bold"), bg="#f3f4f6", fg="#059669")
                title_lbl.pack(pady=(15, 5))
                
                # Progress labels
                lbl_status = tk.Label(progress_pop, text=f"Initializing SolidWorks... (0 / {len(filtered_files)} Completed)", font="TkDefaultFont", bg="#f3f4f6", fg="#1f2937")
                lbl_status.pack(pady=2)
                
                # Filename label (height=2 to reserve space for two lines)
                lbl_file = tk.Label(progress_pop, text="Launching background SolidWorks engine...", font="TkDefaultFont", bg="#f3f4f6", fg="#6b7280", wraplength=400, height=2)
                lbl_file.pack(pady=(0, 10), fill="x")
                
                # Progress bar
                prog_bar = ttk.Progressbar(progress_pop, orient="horizontal", length=380, mode="determinate", maximum=len(filtered_files), style="Custom.Horizontal.TProgressbar")
                prog_bar.pack(pady=5)
                
                is_cancelled = [False]
                
                def cancel_action():
                    is_cancelled[0] = True
                    try:
                        if proc.pid:
                            subprocess.run(
                                f"taskkill /F /T /PID {proc.pid}",
                                shell=True,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL
                            )
                    except Exception:
                        pass
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    try:
                        progress_pop.destroy()
                    except Exception:
                        pass
                    self.write_log("⚠️ Export process cancelled by user.", "warning")

                progress_pop.protocol("WM_DELETE_WINDOW", cancel_action)
                    
                # Cancel Button
                btn_cancel = ttk.Button(progress_pop, text="Cancel", command=cancel_action)
                btn_cancel.pack(pady=(10, 10))
                
                # GUI Updater helper
                def update_progress(curr, total, file_name):
                    try:
                        prog_bar["value"] = curr
                        lbl_status.config(text=f"Exporting... {curr}/{total} files", font="TkDefaultFont")
                        lbl_file.config(text=f"{file_name}", font="TkDefaultFont")
                    except Exception:
                        pass
                        
                def update_config_progress(config_name):
                    try:
                        current_file_text = lbl_file.cget("text")
                        if " (Config: " in current_file_text:
                            current_file_text = current_file_text.split(" (Config: ")[0]
                        elif "\n(Config: " in current_file_text:
                            current_file_text = current_file_text.split("\n(Config: ")[0]
                        current_file_text = current_file_text.strip()
                        lbl_file.config(text=f"{current_file_text} \n(Config: {config_name})", font="TkDefaultFont")
                    except Exception:
                        pass
                        
                def on_finish(returncode, jp):
                    # Re-enable automatic Lock suppression after EXPORT runner exits
                    self.suppress_auto_lock = False
                    if os.path.exists(jp):
                        try:
                            os.remove(jp)
                        except:
                            pass
                        
                    if is_cancelled[0]:
                        try:
                            progress_pop.destroy()
                        except Exception:
                            pass
                        return
                        
                    if returncode == 0:
                        # Show completion message in the progress window instead of a notification popup
                        try:
                            lbl_status.config(text=f"Export Complete! ({len(filtered_files)}/{len(filtered_files)} files)", fg="#dc2626")
                            lbl_file.config(text="✅ SolidWorks export process has completed successfully!", fg="#dc2626", height=2)
                            prog_bar["value"] = len(filtered_files)
                            # Change the Cancel button to a Close button
                            btn_cancel.config(text="Close")
                            btn_cancel.config(command=lambda: progress_pop.destroy())
                            progress_pop.protocol("WM_DELETE_WINDOW", progress_pop.destroy)
                        except Exception:
                            pass
                        self.write_log("✅ Background export process finished successfully.", "success")
                    else:
                        try:
                            lbl_status.config(text=f"Export Failed (Exit Code: {returncode})", fg="#dc2626")
                            lbl_file.config(text=f"❌ Export failed with exit code {returncode}.\nSee the log for the failing file(s).", fg="#dc2626", height=2)
                            btn_cancel.config(text="Close")
                            btn_cancel.config(command=lambda: progress_pop.destroy())
                            progress_pop.protocol("WM_DELETE_WINDOW", progress_pop.destroy)
                        except Exception:
                            pass
                        self.write_log(f"❌ Background export process failed with exit code {returncode}.", "error")
                
                # Background monitoring thread
                def monitor_thread():
                    try:
                        while True:
                            line = proc.stdout.readline()
                            if not line:
                                break
                            
                            line_str = line.strip()
                            if line_str.startswith("[PROGRESS]"):
                                try:
                                    # Format: [PROGRESS] curr/total : filename
                                    parts = line_str.split(":", 1)
                                    prog_info = parts[0].replace("[PROGRESS]", "").strip()
                                    file_name = parts[1].strip()
                                    curr_c, total_c = map(int, prog_info.split("/"))
                                    
                                    # Schedule UI update on main thread
                                    self.after(0, lambda c=curr_c, t=total_c, fn=file_name: update_progress(c, t, fn))
                                except Exception as e:
                                    print(f"Error parsing progress output: {e}")
                            else:
                                if "Switching to configuration:" in line_str or "Using already active configuration:" in line_str:
                                    try:
                                        marker = "Switching to configuration:" if "Switching to configuration:" in line_str else "Using already active configuration:"
                                        config_part = line_str.split(marker)[1].strip()
                                        if " for STEP export" in config_part:
                                            config_part = config_part.split(" for STEP export")[0].strip()
                                        self.after(0, lambda conf=config_part: update_config_progress(conf))
                                    except Exception as e:
                                        print(f"Error parsing configuration progress: {e}")
                                        
                                if line_str:
                                    self.after(0, lambda msg=line_str: self.write_log(f"SolidWorks: {msg}", "info"))
                    except Exception as thread_e:
                        print(f"Error in monitor thread: {thread_e}")
                    finally:
                        proc.wait()
                        self.after(0, lambda: on_finish(proc.returncode, job_path))
                        
                # Start Thread
                threading.Thread(target=monitor_thread, daemon=True).start()
                
            except Exception as run_err:
                # Re-enable automatic Lock suppression on Popen failure
                self.suppress_auto_lock = False
                messagebox.showerror("Error", f"Failed to start background export process: {run_err}")
                if os.path.exists(job_path):
                    try:
                        os.remove(job_path)
                    except:
                        pass
                return
            
        def info_action():
            filtered_files, formats = get_filtered_files_list()
            
            # Calculate counts
            count_slddrw = 0
            count_sldprt = 0
            count_sldasm = 0
            for f in filtered_files:
                f_lower = f.lower()
                if f_lower.endswith(".slddrw"):
                    count_slddrw += 1
                elif f_lower.endswith(".sldprt"):
                    count_sldprt += 1
                elif f_lower.endswith(".sldasm"):
                    count_sldasm += 1
            
            # Sort file list by extension
            filtered_files.sort(key=lambda x: (os.path.splitext(x)[1].lower(), x.lower()))
            
            # Open INFO dialog window
            info_pop = tk.Toplevel(pop)
            info_pop.title("EXPORT Target Files Information")
            info_pop.geometry("600x600")
            info_pop.resizable(False, False)
            info_pop.configure(bg="#f3f4f6")
            info_pop.transient(pop)
            info_pop.grab_set()
            
            # Title Card / Header
            header_card = ttk.Frame(info_pop, style="Card.TFrame")
            header_card.pack(fill="x", padx=15, pady=(15, 10))
            
            lbl_info_title = ttk.Label(header_card, text="Target Summary Statistics", style="TLabel", font="TkDefaultFont", background="#ffffff")
            lbl_info_title.pack(anchor="w", padx=10, pady=(6, 2))
            
            stat_text = (
                f"• Drawings (.slddrw): {count_slddrw} files\n"
                f"• Parts (.sldprt): {count_sldprt} files\n"
                f"• Assemblies (.sldasm): {count_sldasm} files\n"
                f"• Total Matched Targets: {len(filtered_files)} files"
            )
            lbl_stats = ttk.Label(header_card, text=stat_text, style="Card.TLabel", justify="left", font="TkDefaultFont")
            lbl_stats.pack(anchor="w", padx=10, pady=(2, 8))
            
            # Table Card
            table_card = ttk.Frame(info_pop, style="Card.TFrame")
            table_card.pack(fill="both", expand=True, padx=15, pady=5)
            
            # Scrollable Treeview Container
            tbl_container = ttk.Frame(table_card, style="TFrame")
            tbl_container.pack(fill="both", expand=True, padx=10, pady=(10, 5))
            
            # Two columns: path, active
            tree = ttk.Treeview(tbl_container, columns=("path", "active"), show="headings", selectmode="extended")
            tree.heading("path", text="Relative File Path", anchor="w")
            tree.heading("active", text="Active", anchor="center")
            tree.column("path", width=400, anchor="w")
            tree.column("active", width=80, anchor="center")
            
            # Setup tags for status color coding
            tree.tag_configure("active_on", foreground="#1d4ed8")  # Blue for On
            tree.tag_configure("active_off", foreground="#4b5563") # Dark Gray for Off
            
            # Scrollbar
            sb = ttk.Scrollbar(tbl_container, orient="vertical", command=tree.yview)
            tree.configure(yscrollcommand=sb.set)
            
            tree.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
            
            # Ctrl+A binding for select all
            def select_all(event):
                tree.selection_set(tree.get_children())
                return "break"
            tree.bind("<Control-a>", select_all)
            
            # Insert items with extension tag and preserve active states
            for f in filtered_files:
                is_on = True
                if getattr(self, "_export_active_files", None) is not None:
                    is_on = (f in self._export_active_files)
                    
                active_str = "On" if is_on else "Off"
                tag = "active_on" if is_on else "active_off"
                
                tree.insert("", "end", values=(f, active_str), tags=(tag,))
                
            # Control Buttons Panel (On / Off) inside the table card
            ctrl_btn_frm = ttk.Frame(table_card, style="TFrame")
            ctrl_btn_frm.pack(fill="x", side="bottom", padx=10, pady=(5, 10))
            
            def set_active_status(status):
                selected = tree.selection()
                if not selected:
                    return
                for item in selected:
                    # Update column value
                    tree.set(item, "active", status)
                    # Update tags
                    tag = "active_on" if status == "On" else "active_off"
                    tree.item(item, tags=(tag,))
                    
            btn_on = ttk.Button(ctrl_btn_frm, text="On", style="Primary.TButton", command=lambda: set_active_status("On"))
            btn_on.pack(side="left", padx=(0, 5))
            
            btn_off = ttk.Button(ctrl_btn_frm, text="Off", command=lambda: set_active_status("Off"))
            btn_off.pack(side="left", padx=5)
            
            # Close action with caching active files
            def save_and_close():
                active_list = []
                for item in tree.get_children():
                    path_val = tree.set(item, "path")
                    active_val = tree.set(item, "active")
                    if active_val == "On":
                        active_list.append(path_val)
                self._export_active_files = active_list
                self.write_log(f"ℹ️ Export target list adjusted in INFO: {len(active_list)} of {len(tree.get_children())} files active.", "info")
                info_pop.destroy()
                
            # OK button
            btn_close = ttk.Button(info_pop, text="OK", command=save_and_close)
            btn_close.pack(pady=15)

        # Buttons Panel
        btn_frm = ttk.Frame(pop, style="TFrame")
        btn_frm.pack(fill="x", pady=(10, 15), padx=20)
        
        btn_start = ttk.Button(btn_frm, text="Start", style="Primary.TButton", command=start_action)
        btn_start.pack(side="left", expand=True, fill="x", padx=(0, 5))
        
        btn_info = ttk.Button(btn_frm, text="INFO", style="TButton", command=info_action)
        btn_info.pack(side="left", expand=True, fill="x", padx=5)
        
        btn_cancel = ttk.Button(btn_frm, text="Cancel", style="TButton", command=pop.destroy)
        btn_cancel.pack(side="right", expand=True, fill="x", padx=(5, 0))



    @queue_during_bg_tasks
    def open_solidworks(self):
        files = self.get_selected_file_abs_paths()
        if not files:
            self.write_log("Please select at least one SolidWorks file first.", "warning")
            return
            
        def run():
            self.increment_tasks()
            try:
                # 1. Fetch remote locks to adjust local file write permissions for ALL files locked by us/others in the repo.
                locks = {}
                if self.git_service.is_git_repo():
                    try:
                        self.write_log("Analyzing LFS locks to adjust local file write permissions...", "info")
                        locks = self.git_service.get_lfs_locks()
                        
                        import stat
                        cleared_count = 0
                        marked_ro_count = 0
                        for rel_path, lock_info in locks.items():
                            abs_path = os.path.abspath(os.path.join(self.git_service.repo_path, rel_path))
                            if os.path.exists(abs_path):
                                try:
                                    mode = os.stat(abs_path).st_mode
                                    if lock_info.get('is_ours'):
                                        if not (mode & stat.S_IWRITE):
                                            os.chmod(abs_path, mode | stat.S_IWRITE)
                                            cleared_count += 1
                                    else:
                                        if (mode & stat.S_IWRITE):
                                            os.chmod(abs_path, mode & ~stat.S_IWRITE)
                                            marked_ro_count += 1
                                except Exception as ce:
                                    print(f"Failed to adjust attributes on lock file '{abs_path}': {ce}")
                        
                        log_msg = []
                        if cleared_count > 0:
                            log_msg.append(f"cleared read-only on {cleared_count} of your locked files")
                        if marked_ro_count > 0:
                            log_msg.append(f"marked {marked_ro_count} files locked by others as read-only")
                        
                        if log_msg:
                            self.write_log("Synced file permissions: " + ", ".join(log_msg) + ".", "success")
                        else:
                            self.write_log("No repository files needed write-permission adjustments.", "info")
                    except Exception as le:
                        self.write_log(f"Failed to check locks and adjust attributes: {le}", "error")

                # Normalize locks keys to lowercase with forward slashes
                locks_lower = {}
                if self.git_service.is_git_repo():
                    try:
                        locks_lower = {k.lower().replace('\\', '/'): v for k, v in locks.items()}
                    except Exception:
                        pass

                # Determine open options and disk attribute for each file
                file_open_settings = {}
                import stat

                # Pre-process assembly component permissions based on existing lock data
                has_asm = any(os.path.splitext(f)[1].lower() == '.sldasm' for f in files)
                if has_asm and self.git_service.is_git_repo():
                    try:
                        repo_root = os.path.abspath(self.git_service.repo_path)
                        for dirpath, _dirs, filenames in os.walk(repo_root):
                            _dirs[:] = [d for d in _dirs if d not in ('.git', '.backup')]
                            for fname in filenames:
                                if os.path.splitext(fname)[1].lower() not in ('.sldprt', '.sldasm', '.slddrw'):
                                    continue
                                comp_abs = os.path.abspath(os.path.join(dirpath, fname))
                                comp_rel = os.path.relpath(comp_abs, repo_root).replace('\\', '/').lower()
                                if not os.path.exists(comp_abs):
                                    continue
                                comp_is_ours = False
                                if comp_rel in locks_lower:
                                    comp_is_ours = locks_lower[comp_rel].get('is_ours', False)
                                try:
                                    mode = os.stat(comp_abs).st_mode
                                    if comp_is_ours:
                                        if not (mode & stat.S_IWRITE):
                                            os.chmod(comp_abs, mode | stat.S_IWRITE)
                                    elif comp_rel in locks_lower:
                                        if mode & stat.S_IWRITE:
                                            os.chmod(comp_abs, mode & ~stat.S_IWRITE)
                                except Exception:
                                    pass
                    except Exception as asm_e:
                        self.write_log(f"Warning: Failed to pre-process component permissions for assembly: {asm_e}", "warning")

                for file in files:
                    abs_file_path = os.path.abspath(file)
                    file_rel = os.path.relpath(abs_file_path, self.git_service.repo_path).replace('\\', '/').lower()
                    
                    is_ours = False
                    is_locked = False
                    if not self.git_service.is_git_repo():
                        is_ours = True
                    else:
                        if file_rel in locks_lower:
                            is_ours = locks_lower[file_rel].get('is_ours', False)
                            is_locked = is_ours
                        else:
                            # Try to lock it (only when Auto Lock is enabled)
                            if self.auto_lock_var.get():
                                try:
                                    self.write_log(f"Attempting to lock '{os.path.basename(file)}'...", "info")
                                    self.git_service.lock_file(file)
                                    is_ours = True
                                    is_locked = True
                                    locks_lower[file_rel] = {'is_ours': True, 'owner': 'me'}
                                    self.write_log(f"Successfully locked '{os.path.basename(file)}'.", "success")
                                except Exception as le:
                                    self.write_log(f"Failed to lock '{os.path.basename(file)}' (will open as Read-Only): {le}", "warning")
                                    is_ours = False
                            else:
                                # Auto Lock is OFF: open without acquiring an LFS lock
                                is_ours = True
                    
                    # Set appropriate permissions on disk and record target open options
                    if is_ours:
                        try:
                            if os.path.exists(abs_file_path):
                                mode = os.stat(abs_file_path).st_mode
                                os.chmod(abs_file_path, mode | stat.S_IWRITE)
                        except Exception as chmod_e:
                            print(f"Failed to clear read-only on '{abs_file_path}': {chmod_e}")
                        file_open_settings[abs_file_path] = {
                            # 1 = swOpenDocOptions_Silent
                            'options': 1,
                            'is_ours': True,
                            'locked': is_locked
                        }
                    else:
                        try:
                            if os.path.exists(abs_file_path):
                                mode = os.stat(abs_file_path).st_mode
                                os.chmod(abs_file_path, mode & ~stat.S_IWRITE)
                        except Exception as chmod_e:
                            print(f"Failed to set read-only on '{abs_file_path}': {chmod_e}")
                        file_open_settings[abs_file_path] = {
                            # 1 = swOpenDocOptions_Silent, 2 = swOpenDocOptions_ReadOnly
                            'options': 1 | 2,
                            'is_ours': False,
                            'locked': False
                        }

                # 1. Try to connect to an existing SolidWorks instance
                sw_app = self.sw_service._get_sw_app()
                if sw_app:
                    import pythoncom
                    import win32com.client
                    pythoncom.CoInitialize()
                    
                    errors_ref = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
                    warnings_ref = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
                    
                    for file in files:
                        abs_file_path = os.path.abspath(file)
                        ext = os.path.splitext(file)[1].lower()
                        
                        doc_type = 1  # swDocPART
                        if ext == '.sldprt':
                            doc_type = 1
                        elif ext == '.sldasm':
                            doc_type = 2
                        elif ext == '.slddrw':
                            doc_type = 3
                            
                        try:
                            settings = file_open_settings.get(abs_file_path, {'options': 1, 'is_ours': True, 'locked': False})
                            open_opt = settings['options']
                            is_ours_lock = settings['is_ours']
                            is_locked = settings.get('locked', False)
                            
                            # Open Doc
                            doc = sw_app.OpenDoc6(abs_file_path, doc_type, open_opt, "", errors_ref, warnings_ref)
                            if doc:
                                try:
                                    title = self.sw_service._call_com_method(doc, 'GetTitle')
                                    # Option: 2 = swUserDecision
                                    self.sw_service._call_com_method(sw_app, 'ActivateDoc3', title, True, 2, errors_ref)
                                    if is_ours_lock and is_locked:
                                        # [Bug 2 fix] Store relative paths (lowercase) relative to the repo in
                                        # files_locked_by_us, not absolute paths, so that path comparison
                                        # with _monitor_sw_loop matches correctly and auto-unlock works.
                                        _rel = os.path.relpath(abs_file_path, self.git_service.repo_path).replace('\\', '/').lower()
                                        self.files_locked_by_us.add(_rel)
                                except Exception as ae:
                                    print(f"Failed to activate document: {ae}")
                                self.task_queue.put(('success', f"Opened '{os.path.basename(file)}' in the running SolidWorks.", None))
                            else:
                                self.task_queue.put(('error', f"Failed to open '{os.path.basename(file)}' in running SolidWorks. (OpenDoc6 returned NULL)", None))
                        except Exception as e:
                            self.task_queue.put(('error', f"Failed to open '{os.path.basename(file)}' in running SolidWorks: {e}", None))
                
                    # Component auto-lock via COM: query SW for all open documents
                    if has_asm and self.auto_lock_var.get():
                        import time
                        time.sleep(1)
                        try:
                            open_docs = self.sw_service.get_all_open_documents()
                            repo_root = os.path.abspath(self.git_service.repo_path).replace("\\", "/")
                            selected_abs = set(os.path.abspath(f) for f in files)
                            comp_paths = []
                            for sw_doc in open_docs:
                                sw_path = sw_doc['path'].replace("\\", "/")
                                if sw_path.lower().startswith(repo_root.lower()):
                                    sw_abs = os.path.abspath(sw_path)
                                    if sw_abs not in selected_abs:
                                        comp_paths.append(sw_abs)
                            if comp_paths:
                                self.write_log(f"Auto-locking {len(comp_paths)} assembly components detected in SolidWorks...", "info")
                                results = self.git_service.batch_lock_files(comp_paths, max_workers=10)
                                for p, success, _msg in results:
                                    if success:
                                        _rel = p.replace('\\', '/').lower()
                                        self.files_locked_by_us.add(_rel)
                                        abs_p = os.path.join(self.workspace_path, p)
                                        if os.path.exists(abs_p):
                                            try:
                                                os.chmod(abs_p, os.stat(abs_p).st_mode | stat.S_IWRITE)
                                            except Exception:
                                                pass
                                        self.write_log(f"Auto-locked component '{os.path.basename(p)}'.", "info")
                                self.task_queue.put(('callback', None, self.refresh_file_list))
                        except Exception as ce:
                            print(f"Component auto-lock error: {ce}")
                else:
                    # 2. SolidWorks is not running, launch a new instance
                    path = self.load_solidworks_path()
                    if os.path.exists(path):
                        errors = []
                        import subprocess
                        for file in files:
                            abs_file_path = os.path.abspath(file)
                            settings = file_open_settings.get(abs_file_path, {'options': 1, 'is_ours': True, 'locked': False})
                            is_ours_lock = settings['is_ours']
                            is_locked = settings.get('locked', False)
                            
                            try:
                                subprocess.Popen([path, abs_file_path])
                                if is_ours_lock and is_locked:
                                    _rel = os.path.relpath(abs_file_path, self.git_service.repo_path).replace('\\', '/').lower()
                                    self.files_locked_by_us.add(_rel)
                            except Exception as e:
                                errors.append(f"Failed to open {os.path.basename(file)} in SolidWorks: {e}")
                        if errors:
                            self.task_queue.put(('error', "\n".join(errors), None))
                    else:
                        errors = []
                        for file in files:
                            abs_file_path = os.path.abspath(file)
                            settings = file_open_settings.get(abs_file_path, {'options': 1, 'is_ours': True, 'locked': False})
                            is_ours_lock = settings['is_ours']
                            is_locked = settings.get('locked', False)
                            
                            try:
                                os.startfile(abs_file_path)
                                if is_ours_lock and is_locked:
                                    _rel = os.path.relpath(abs_file_path, self.git_service.repo_path).replace('\\', '/').lower()
                                    self.files_locked_by_us.add(_rel)
                            except Exception as e:
                                errors.append(f"Failed to open {os.path.basename(file)} in SolidWorks: {e}")
                        if errors:
                            err_msg = f"SolidWorks executable not found at path: {path}. Fallback failed:\n" + "\n".join(errors)
                            self.task_queue.put(('error', err_msg, None))
                        else:
                            warn_msg = f"SolidWorks executable not found at '{path}'. Opened using system default association."
                            self.task_queue.put(('success', warn_msg, None))
                    
                    # Component auto-lock for new SW instance: delayed COM query
                    if has_asm and self.auto_lock_var.get():
                        def _delayed_component_lock():
                            import time
                            for _ in range(15):
                                time.sleep(2)
                                try:
                                    sw = self.sw_service._get_sw_app()
                                    if sw:
                                        time.sleep(2)
                                        open_docs = self.sw_service.get_all_open_documents()
                                        repo_root = os.path.abspath(self.git_service.repo_path).replace("\\", "/")
                                        selected_abs = set(os.path.abspath(f) for f in files)
                                        comp_paths = []
                                        for sw_doc in open_docs:
                                            sw_path = sw_doc['path'].replace("\\", "/")
                                            if sw_path.lower().startswith(repo_root.lower()):
                                                sw_abs = os.path.abspath(sw_path)
                                                if sw_abs not in selected_abs:
                                                    comp_paths.append(sw_abs)
                                        if comp_paths:
                                            self.write_log(f"Auto-locking {len(comp_paths)} assembly components...", "info")
                                            results = self.git_service.batch_lock_files(comp_paths, max_workers=10)
                                            for p, success, _msg in results:
                                                if success:
                                                    _rel = p.replace('\\', '/').lower()
                                                    self.files_locked_by_us.add(_rel)
                                                    abs_p = os.path.join(self.workspace_path, p)
                                                    if os.path.exists(abs_p):
                                                        try:
                                                            os.chmod(abs_p, os.stat(abs_p).st_mode | stat.S_IWRITE)
                                                        except Exception:
                                                            pass
                                                    self.write_log(f"Auto-locked component '{os.path.basename(p)}'.", "info")
                                            self.task_queue.put(('callback', None, self.refresh_file_list))
                                            break
                                except Exception:
                                    pass
                        
                        threading.Thread(target=_delayed_component_lock, daemon=True).start()
            finally:
                self.decrement_tasks()
                
        threading.Thread(target=run, daemon=True).start()

    @queue_during_bg_tasks
    def discard_changes(self):
        selected_items = self.tree.selection()
        if not selected_items:
            self.write_log("Select at least one file to discard changes.", "warning")
            return
            
        files_to_discard = [self.tree.item(item, 'values')[0].replace("\\", "/") for item in selected_items]
        
        ans = messagebox.askyesno(
            "Confirm Discard", 
            f"Are you sure you want to discard all local changes for the selected {len(files_to_discard)} files?\n\n"
            "⚠️ Warning: This will overwrite or delete your local modifications and cannot be undone.\n"
            "Locked files will be automatically unlocked after discarding."
        )
        if not ans:
            return
            
        self.btn_discard.state(["disabled"])
        
        def run():
            self.increment_tasks()
            import stat
            try:
                # Run check_sw_open_state in worker thread
                for file_rel_path in files_to_discard:
                    if not self.check_sw_open_state(file_rel_path):
                        return
                        
                discard_errors = []
                unlock_errors = []
                
                try:
                    self.git_service.discard_changes(files_to_discard)
                except Exception as e:
                    discard_errors.append(str(e))
                
                # After discard, unlock any files that are locked by us
                for file_rel_path in files_to_discard:
                    rel_path_lower = file_rel_path.lower().replace("\\", "/")
                    is_locked_by_us = any(f.lower() == rel_path_lower for f in self.files_locked_by_us)
                    is_manually_locked = any(f.lower() == rel_path_lower for f in self.files_manually_locked_by_us)
                    if is_locked_by_us or is_manually_locked:
                        try:
                            self.git_service.unlock_file(file_rel_path)
                            
                            # Clean up both tracking sets
                            matched = None
                            for f in self.files_locked_by_us:
                                if f.lower() == rel_path_lower:
                                    matched = f
                                    break
                            if matched:
                                self.files_locked_by_us.discard(matched)
                            for f in self.files_manually_locked_by_us:
                                if f.lower() == rel_path_lower:
                                    self.files_manually_locked_by_us.discard(f)
                                    break
                            
                            # Set disk to read-only after unlock
                            abs_path = os.path.abspath(os.path.join(self.workspace_path, file_rel_path))
                            if os.path.exists(abs_path):
                                mode = os.stat(abs_path).st_mode
                                os.chmod(abs_path, mode & ~stat.S_IWRITE)
                        except Exception as e:
                            unlock_errors.append(f"Failed to unlock {file_rel_path}: {e}")
                
                # Build result message
                msg_parts = []
                if not discard_errors:
                    msg_parts.append(f"Discarded changes for {len(files_to_discard)} files")
                else:
                    msg_parts.append(f"Discarded with errors: {'; '.join(discard_errors)}")
                    
                unlocked_count = len(files_to_discard) - len(unlock_errors) if not discard_errors else 0
                if unlock_errors:
                    msg_parts.append(f"Unlocked with errors: {'; '.join(unlock_errors)}")
                elif unlocked_count > 0:
                    msg_parts.append(f"Unlocked {unlocked_count} file(s)")
                
                final_msg = ". ".join(msg_parts) + "."
                
                if discard_errors or unlock_errors:
                    self.task_queue.put(('error', f"⚠️ {final_msg}", self.refresh_file_list))
                else:
                    self.task_queue.put(('success', f"✅ {final_msg}", self.refresh_file_list))
            finally:
                self.decrement_tasks()
                
        threading.Thread(target=run, daemon=True).start()


    def find_top_assemblies(self):
        """Scan all visible .sldasm files via a background SolidWorks subprocess to find
        top-level assemblies (those not referenced by any other assembly) and highlight
        them in red in the file table."""
        if not self.git_service.is_git_repo():
            self.write_log("Not a Git repository.", "warning")
            return

        # Collect visible .sldasm file paths from the current file table
        asm_files = []
        for item in self.tree.get_children():
            values = self.tree.item(item, 'values')
            if values:
                file_path = values[0].replace("\\", "/")
                if file_path.lower().endswith(".sldasm"):
                    asm_files.append(file_path)

        if not asm_files:
            self.write_log("No .sldasm files in the current file list to scan.", "warning")
            return

        self.write_log(f"🔍 Find Top: scanning {len(asm_files)} assembly file(s) in background...", "info")
        self.btn_find_top.state(["disabled"])
        self.increment_tasks()

        # Store current top-level set to clear previous highlights
        self._top_asm_set = set()

        script_dir = os.path.dirname(os.path.abspath(__file__))
        runner_path = os.path.join(script_dir, "sw_top_finder.py")

        files_arg = ",".join(asm_files)

        # Resolve the SolidWorks executable from config.json so the scanner launches
        # exactly the configured installation instead of a hardcoded default path.
        sldworks_exe = self.load_solidworks_path()
        try:
            sldworks_exe = os.path.abspath(os.path.expandvars(sldworks_exe))
        except Exception:
            pass
        self.write_log(f"Find Top: SolidWorks executable from config.json: {sldworks_exe}", "info")

        def run():
            bg_paused = False
            try:
                if hasattr(self, "bg_diff_worker"):
                    self.bg_diff_worker.pause_and_wait(timeout=20.0)
                    bg_paused = True

                import subprocess
                env_vars = os.environ.copy()
                env_vars["PYTHONIOENCODING"] = "utf-8"
                env_vars["GIT4SW_SOLIDWORKS_PATH"] = sldworks_exe

                cmd = [
                    sys.executable, "-u", runner_path, self.workspace_path,
                    "--files", files_arg,
                    "--solidworks-path", sldworks_exe,
                ]
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    encoding="utf-8",
                    errors="replace",
                    env=env_vars
                )

                json_result = None
                for line in proc.stdout:
                    clean = line.strip()
                    if not clean:
                        continue
                    # Try to parse JSON (last line)
                    if clean.startswith("{"):
                        try:
                            json_result = json.loads(clean)
                        except:
                            pass
                    else:
                        if clean.startswith("[PROGRESS]"):
                            # Could update a progress bar here
                            pass
                        elif clean.startswith("TOP:"):
                            self.write_log(f"  {clean}", "info")
                        elif clean.startswith("[") and "/" in clean:
                            self.write_log(f"  {clean}", "info")
                        elif any(kw in clean for kw in ["Scanning", "Scan complete", "Found", "Connected", "Launching", "References"]):
                            self.write_log(f"  {clean}", "info")

                proc.wait()
                returncode = proc.returncode

                if json_result and json_result.get("error"):
                    self.task_queue.put(('error', f"❌ Find Top failed: {json_result['error']}", None))
                elif json_result and json_result.get("top_assemblies") is not None:
                    top_list = json_result["top_assemblies"]
                    # Normalize to match table display (backslash, relative)
                    top_set = set()
                    for t in top_list:
                        # t is a normalized lowercase absolute path with forward slashes
                        # Convert to relative path with backslash for table matching
                        try:
                            rel = os.path.relpath(t, self.workspace_path).replace("/", "\\").lower()
                            top_set.add(rel)
                        except:
                            top_set.add(t.lower())

                    self._top_asm_set = top_set
                    count = len(top_list)
                    if count > 0:
                        self.task_queue.put(('success', f"✅ Find Top complete: {count} top-level assembly(ies) found. Highlighted in red.", self._apply_top_asm_highlight))
                    else:
                        self.task_queue.put(('success', f"✅ Find Top complete: no top-level assemblies found.", None))
                else:
                    if returncode != 0:
                        self.task_queue.put(('error', f"❌ Find Top failed with exit code {returncode}.", None))
                    else:
                        self.task_queue.put(('error', "❌ Find Top: no result received from scanner.", None))
            except Exception as e:
                self.task_queue.put(('error', f"❌ Find Top failed: {e}", None))
            finally:
                if bg_paused and hasattr(self, "bg_diff_worker"):
                    self.bg_diff_worker.resume()
                self.decrement_tasks()
                self.task_queue.put(('callback', None, lambda: self.btn_find_top.state(["!disabled"])))

        threading.Thread(target=run, daemon=True).start()

    def _apply_top_asm_highlight(self):
        """Apply red tag to top-level assembly rows in the file table."""
        if not getattr(self, '_top_asm_set', None):
            return
        for item in self.tree.get_children():
            values = self.tree.item(item, 'values')
            if values:
                file_path = values[0]
                file_path_lower = file_path.lower()
                if file_path_lower in self._top_asm_set:
                    # Apply top_asm tag (red) while keeping extension tag
                    self.tree.treeview.item(item, tags=("top_asm",))
                else:
                    # Restore original extension-based tag
                    _, ext = os.path.splitext(file_path)
                    ext_lower = ext.lower()
                    if ext_lower == ".sldprt":
                        self.tree.treeview.item(item, tags=("sldprt",))
                    elif ext_lower == ".sldasm":
                        self.tree.treeview.item(item, tags=("sldasm",))
                    elif ext_lower == ".slddrw":
                        self.tree.treeview.item(item, tags=("slddrw",))
                    else:
                        self.tree.treeview.item(item, tags=("default_ext",))


    def process_queue(self):
        """Processes signals from background threads to avoid freezing the UI thread."""
        try:
            while True:
                msg_type, content, callback = self.task_queue.get_nowait()
                became_idle = False
                
                # Update bg_tasks_count first
                if msg_type == 'bg_task_start':
                    self.bg_tasks_count += 1
                    self.lbl_status_indicator.config(text="● Working", fg="#ef4444")
                    self.update_terminate_btn_state(True)
                    self.on_file_selected_change()
                elif msg_type == 'bg_task_end':
                    self.bg_tasks_count = max(0, self.bg_tasks_count - 1)
                    if self.bg_tasks_count == 0:
                        became_idle = True
                        self.lbl_status_indicator.config(text="● Idle", fg="#10b981")
                        self.update_terminate_btn_state(False)
                
                # Restore button states only when transitioning from Working -> Idle
                if became_idle and self.bg_tasks_count == 0:
                    is_repo = self.git_service.is_git_repo()
                    self.btn_lock.config(text="Lock")
                    if is_repo:
                        # First enable all buttons, then disable them based on file list status
                        self.btn_lock.state(["!disabled"])
                        self.btn_unlock.state(["!disabled"])
                        self.btn_force_unlock.state(["!disabled"])
                        self.btn_save_ver.state(["!disabled"])
                        self.btn_save_all.state(["!disabled"])
                        self.btn_sync.state(["!disabled"])
                        if hasattr(self, 'btn_cleanup_lfs'):
                            self.btn_cleanup_lfs.state(["!disabled"])
                        self.btn_merge.state(["!disabled"])
                        self.btn_discard.state(["!disabled"])
                        if hasattr(self, 'btn_clone'):
                            self.btn_clone.state(["!disabled"])
                        # Re-adjust Lock/Unlock/Discard buttons based on file list status
                        self.update_button_states_by_file_list()
                    else:
                        self.btn_lock.state(["disabled"])
                        self.btn_unlock.state(["disabled"])
                        self.btn_force_unlock.state(["disabled"])
                        self.btn_save_ver.state(["disabled"])
                        self.btn_save_all.state(["disabled"])
                        self.btn_sync.state(["disabled"])
                        if hasattr(self, 'btn_cleanup_lfs'):
                            self.btn_cleanup_lfs.state(["disabled"])
                        self.btn_merge.state(["disabled"])
                        self.btn_discard.state(["disabled"])
                        if hasattr(self, 'btn_clone'):
                            self.btn_clone.state(["!disabled"])
                            
                    self.btn_save_ver.config(text="Upload Selected File Version")
                    self.btn_save_all.config(text="Upload Every Files Version")
                    self.btn_sync.config(text="Get Latest Version (Sync)")
                    self.btn_restore.state(["!disabled"])
                    self.btn_restore_latest.state(["!disabled"])
                    self.btn_edrawings.state(["!disabled"])
                    self.btn_solidworks.state(["!disabled"])
                    self.on_file_selected_change()
                    if self.pending_button_tasks:
                        next_task = self.pending_button_tasks.pop(0)
                        self.after(10, next_task)
                
                if msg_type == 'success':
                    self.write_log(content, "success")
                elif msg_type == 'error':
                    self.write_log(content, "error")
                elif msg_type == 'silent_error':
                    print(content)
                elif msg_type == 'log':
                    msg_content, log_type = content
                    self.write_log(msg_content, log_type)
                elif msg_type == 'sw_status':
                    # SolidWorks live monitor state update
                    if content is not None:
                        if isinstance(content, dict):
                            self.lbl_sw_status_active.config(text=f"• SolidWorks: {content.get('active', '-')}")
                            self.lbl_sw_status_open.config(text=f"• Opened Files: {content.get('open_files', '-')}")
                            self.lbl_sw_status_locked.config(text=f"• Locked Files: {content.get('locked_files', '-')}")
                            self.lbl_sw_status_total.config(text=f"• Total Files: {content.get('total_files', '-')}")
                            self.lbl_sw_status_repo_size.config(text=f"• Repository Size: {content.get('repo_size', '-')}")
                            self.lbl_sw_status_repo_start.config(text=f"• Repository Start: {content.get('repo_start', '-')}")
                        else:
                            self.write_log(content, "info")
                    
                if callback:
                    callback()
                    
        except queue.Empty:
            pass
            
        self.after(100, self.process_queue)

    @staticmethod
    def _compute_dir_size_fast(root_path):
        """Iterative os.scandir directory size sum (much faster than os.walk + os.path.getsize on Windows)."""
        total = 0
        stack = [root_path]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        try:
                            if entry.is_symlink():
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                total += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            pass
            except OSError:
                pass
        return total

    def _monitor_sw_loop(self):
        """Runs in a background thread to poll SolidWorks active files without blocking UI thread."""
        # Initialize counter so the very first cycle always fetches locks
        # (cleans up phantom locks from a previous session immediately on startup).
        lock_fetch_counter = 10
        last_locks_snapshot = None
        last_repo_path_norm = None
        while self.sw_monitor_active:
            try:
                open_docs = self.sw_service.get_all_open_documents()
                current_open_files = set()
                repo_path_norm = os.path.abspath(self.git_service.repo_path).replace("\\", "/")
                if repo_path_norm != last_repo_path_norm:
                    last_locks_snapshot = None
                    lock_fetch_counter = 10
                    last_repo_path_norm = repo_path_norm
                
                # 1. Resolve relative paths of open files in repo
                for doc in open_docs:
                    filepath = doc['path']
                    if filepath:
                        filepath_norm = os.path.abspath(filepath).replace("\\", "/")
                        if filepath_norm.lower().startswith(repo_path_norm.lower()):
                            rel_path = filepath_norm[len(repo_path_norm):].strip("/")
                            if rel_path:
                                corrected_path = self.git_service.get_correct_filepath_casing(rel_path)
                                current_open_files.add(corrected_path)
                
                curr_open_lower = {f.lower() for f in current_open_files}
                last_open_lower = {f.lower() for f in self.last_open_files}

                # 2. Fetch locks:
                #    - Always when the set of open files changes (for auto-lock/unlock decisions)
                #    - Periodically (every ~30-60s) for reconciliation and phantom lock cleanup
                lock_fetch_counter += 1
                should_fetch_locks = (curr_open_lower != last_open_lower) or (lock_fetch_counter >= 10)
                if should_fetch_locks:
                    lock_fetch_counter = 0
                locks = {}
                locks_changed = False
                if should_fetch_locks:
                    try:
                        locks = self.git_service.get_lfs_locks()
                        locks_snapshot = {
                            k.lower().replace("\\", "/"): (v.get('owner'), bool(v.get('is_ours')))
                            for k, v in locks.items()
                        }
                        locks_changed = (last_locks_snapshot is None) or (locks_snapshot != last_locks_snapshot)
                        last_locks_snapshot = locks_snapshot
                    except Exception as e:
                        print(f"Error fetching LFS locks: {e}")
                
                locks_lower = {k.lower().replace("\\", "/"): v for k, v in locks.items()}
                
                # 2a. Reconcile files_locked_by_us with server state:
                #     Remove entries for locks that no longer exist on the server
                #     (were unlocked from another machine, force-unlocked by another user, etc.)
                if locks:
                    stale_in_auto = []
                    for f in self.files_locked_by_us:
                        f_lower = f.lower().replace("\\", "/")
                        if f_lower not in locks_lower:
                            stale_in_auto.append(f)
                        elif not locks_lower[f_lower].get('is_ours'):
                            stale_in_auto.append(f)
                    for f in stale_in_auto:
                        self.files_locked_by_us.discard(f)
                    stale_in_manual = []
                    for f in self.files_manually_locked_by_us:
                        f_lower = f.lower().replace("\\", "/")
                        if f_lower not in locks_lower:
                            stale_in_manual.append(f)
                        elif not locks_lower[f_lower].get('is_ours'):
                            stale_in_manual.append(f)
                    for f in stale_in_manual:
                        self.files_manually_locked_by_us.discard(f)
                
                # 3. Detect newly opened files -> collect for batch auto-lock
                files_to_auto_lock = []
                for rel_path in current_open_files:
                    was_open = any(f.lower() == rel_path.lower() for f in self.last_open_files)
                    if not was_open:
                        rel_path_lower = rel_path.lower().replace("\\", "/")
                        locked_by_others = False

                        # A. Check newly fetched locks from remote
                        if rel_path_lower in locks_lower:
                            is_ours = locks_lower[rel_path_lower]['is_ours']
                            if is_ours:
                                self.files_locked_by_us.add(rel_path)
                            else:
                                locked_by_others = True

                        # B. Check cached files_data in case remote lock fetch was bypassed or failed
                        if not locked_by_others and getattr(self, 'files_data', None):
                            for f in self.files_data:
                                if f['file'].lower().replace("\\", "/") == rel_path_lower:
                                    if f.get('locked', False):
                                        if f.get('is_our_lock', False):
                                            self.files_locked_by_us.add(rel_path)
                                        else:
                                            locked_by_others = True
                                    break

                        if not locked_by_others:
                            is_already_locked_by_us = any(x.lower() == rel_path_lower for x in self.files_locked_by_us)
                            if not is_already_locked_by_us and not getattr(self, 'suppress_auto_lock', False) and self.auto_lock_var.get():
                                files_to_auto_lock.append(rel_path)

                # 4. Detect closed files -> collect for batch auto-unlock
                auto_unlock_map = {}
                for rel_path in self.last_open_files:
                    is_still_open = any(f.lower() == rel_path.lower() for f in current_open_files)
                    if not is_still_open:
                        is_locked_by_us = False
                        matched_path = None
                        for f in self.files_locked_by_us:
                            if f.lower() == rel_path.lower():
                                is_locked_by_us = True
                                matched_path = f
                                break

                        if is_locked_by_us:
                            rel_path_lower = rel_path.lower().replace("\\", "/")
                            locked_by_others = False

                            if rel_path_lower in locks_lower:
                                is_ours = locks_lower[rel_path_lower]['is_ours']
                                if not is_ours:
                                    locked_by_others = True

                            if not locked_by_others and getattr(self, 'files_data', None):
                                for f in self.files_data:
                                    if f['file'].lower().replace("\\", "/") == rel_path_lower:
                                        if f.get('locked', False) and not f.get('is_our_lock', False):
                                            locked_by_others = True
                                        break

                            if locked_by_others:
                                if matched_path in self.files_locked_by_us:
                                    self.files_locked_by_us.remove(matched_path)
                            else:
                                if self.auto_lock_var.get():
                                    auto_unlock_map[rel_path] = matched_path

                # 4b. Retry failed auto-unlocks and clean up phantom locks.
                #     A "phantom lock" is a lock that is ours on the server but:
                #       - the file is NOT currently open in SolidWorks, AND
                #       - it is NOT in files_locked_by_us (auto-lock tracking set), AND
                #       - it is NOT in files_manually_locked_by_us (manual lock tracking set)
                #     This happens when:
                #       - A previous auto-unlock failed silently
                #       - The app was restarted (tracking sets are in-memory)
                #       - SolidWorks crashed while files were open
                #     We also retry auto-unlock for files in files_locked_by_us that are
                #     no longer open but were not picked up by step 4 (e.g., they were
                #     never in last_open_files because the app just started).
                if locks and self.auto_lock_var.get():
                    curr_open_lower_check = {f.lower().replace("\\", "/") for f in current_open_files}
                    for lock_path_lower, lock_info in locks_lower.items():
                        if not lock_info.get('is_ours'):
                            continue
                        # Skip files that are currently open in SolidWorks
                        if lock_path_lower in curr_open_lower_check:
                            continue
                        # Skip files that were manually locked via the Lock button
                        is_manual = any(f.lower().replace("\\", "/") == lock_path_lower for f in self.files_manually_locked_by_us)
                        if is_manual:
                            continue
                        # Skip files already queued for unlock in step 4
                        already_queued = any(k.lower() == lock_path_lower for k in auto_unlock_map)
                        if already_queued:
                            continue
                        # Check if this file is in our auto-lock tracking set
                        in_auto_set = any(f.lower().replace("\\", "/") == lock_path_lower for f in self.files_locked_by_us)
                        if in_auto_set:
                            # Auto-locked file that is no longer open but wasn't caught by
                            # step 4 (e.g., app just started, last_open_files was empty).
                            # Retry the unlock.
                            matched = None
                            for f in self.files_locked_by_us:
                                if f.lower().replace("\\", "/") == lock_path_lower:
                                    matched = f
                                    break
                            if matched:
                                auto_unlock_map[lock_path_lower] = matched
                        else:
                            # Phantom lock: locked by us on server, not open, not in any
                            # tracking set. Add to auto-unlock map and tracking set so it
                            # gets removed after unlock.
                            auto_unlock_map[lock_path_lower] = lock_path_lower
                            self.files_locked_by_us.add(lock_path_lower)

                # 5. Batch auto-lock in a single thread
                if files_to_auto_lock:
                    def batch_auto_lock():
                        self.increment_tasks()
                        try:
                            results = self.git_service.batch_lock_files(files_to_auto_lock, max_workers=5)
                            for path, success, msg in results:
                                if success:
                                    self.files_locked_by_us.add(path)
                                    abs_p = os.path.join(self.workspace_path, path)
                                    if os.path.exists(abs_p):
                                        try:
                                            os.chmod(abs_p, os.stat(abs_p).st_mode | stat.S_IWRITE)
                                        except Exception:
                                            pass
                                    self.task_queue.put(('sw_status', f"Automatically locked {path}", None))
                                else:
                                    self.task_queue.put(('silent_error', f"Auto-lock failed for {path}: {msg}", None))
                        finally:
                            self.decrement_tasks()
                        import time
                        time.sleep(0.75)
                        if self.bg_tasks_count == 0:
                            self.task_queue.put(('callback', None, self.refresh_file_list))
                    threading.Thread(target=batch_auto_lock, daemon=True).start()

                # 6. Batch auto-unlock in a single thread
                if auto_unlock_map:
                    def batch_auto_unlock():
                        self.increment_tasks()
                        try:
                            results = self.git_service.batch_unlock_files(list(auto_unlock_map.keys()), max_workers=5)
                            for path, success, msg in results:
                                if success:
                                    # Find matching entry in auto_unlock_map (case-insensitive,
                                    # because phantom lock keys are lowercased but batch_unlock_files
                                    # returns corrected-casing paths)
                                    remove_target = None
                                    for k, v in auto_unlock_map.items():
                                        if k.lower() == path.lower():
                                            remove_target = v
                                            break
                                    if remove_target:
                                        for f in list(self.files_locked_by_us):
                                            if f.lower() == remove_target.lower():
                                                self.files_locked_by_us.discard(f)
                                                break
                                    abs_p = os.path.join(self.workspace_path, path)
                                    if os.path.exists(abs_p):
                                        try:
                                            os.chmod(abs_p, os.stat(abs_p).st_mode & ~stat.S_IWRITE)
                                        except Exception:
                                            pass
                                    self.task_queue.put(('sw_status', f"Automatically unlocked {path}", None))
                                else:
                                    self.task_queue.put(('silent_error', f"Auto-unlock failed for {path}: {msg}", None))
                        finally:
                            self.decrement_tasks()
                        import time
                        time.sleep(0.75)
                        if self.bg_tasks_count == 0:
                            self.task_queue.put(('callback', None, self.refresh_file_list))
                    threading.Thread(target=batch_auto_unlock, daemon=True).start()

                # 7. Build status message/dictionary for Dashboard
                prev_sw_running = getattr(self, '_sw_is_running', False)
                is_active = self.sw_service._get_sw_app() is not None
                self._sw_is_running = is_active
                if is_active and not prev_sw_running and hasattr(self, "bg_diff_worker"):
                    self.bg_diff_worker._sw_not_running_until = 0.0
                    self.bg_diff_worker._wake_event.set()
                active_text = "Active" if is_active else "Inactive"
                total_files = len(self.files_data) if getattr(self, 'files_data', None) else 0
                num_open = len(open_docs) if open_docs else 0
                num_locked = sum(1 for f in self.files_data if f.get('locked')) if getattr(self, 'files_data', None) else 0
                
                # Calculate Repository Size (throttled: initial, repo change, or every >=120s on Dashboard)
                now_mono = time.monotonic()
                need_size_refresh = (
                    getattr(self, '_cached_repo_size_path', '') != repo_path_norm
                    or getattr(self, '_cached_repo_size_time', 0.0) == 0.0
                    or (
                        now_mono - getattr(self, '_cached_repo_size_time', 0.0) >= 120.0
                        and getattr(self, 'current_view_index', 0) == 0
                    )
                )
                if need_size_refresh:
                    repo_size = self._compute_dir_size_fast(self.git_service.repo_path)

                    def format_size(size_in_bytes):
                        if size_in_bytes < 1024:
                            return f"{size_in_bytes} B"
                        elif size_in_bytes < 1024 * 1024:
                            return f"{size_in_bytes / 1024:.2f} KB"
                        elif size_in_bytes < 1024 * 1024 * 1024:
                            return f"{size_in_bytes / (1024 * 1024):.2f} MB"
                        else:
                            return f"{size_in_bytes / (1024 * 1024 * 1024):.2f} GB"

                    self._cached_repo_size_str = format_size(repo_size)
                    self._cached_repo_size_time = now_mono
                    self._cached_repo_size_path = repo_path_norm

                repo_size_str = self._cached_repo_size_str

                # Get first commit info (cached — only fetch once or when repo changes)
                if not hasattr(self, '_cached_repo_start') or self._cached_repo_start is None:
                    try:
                        author, date_str = self.git_service.get_first_commit_info()
                        if author and date_str:
                            self._cached_repo_start = f"{date_str} by {author}"
                        else:
                            self._cached_repo_start = "-"
                    except Exception:
                        self._cached_repo_start = "-"
                repo_start_str = self._cached_repo_start

                status_data = {
                    'active': active_text,
                    'total_files': total_files,
                    'open_files': num_open,
                    'locked_files': num_locked,
                    'repo_size': repo_size_str,
                    'repo_start': repo_start_str
                }
                
                # Update status label & refresh file list ONLY when state actually changed
                open_changed = (curr_open_lower != last_open_lower)
                callback_fn = None
                if open_changed:
                    if self.bg_tasks_count == 0:
                        preloaded = locks if should_fetch_locks else None
                        callback_fn = lambda lks=preloaded: self.refresh_file_list(preloaded_locks=lks)
                elif locks_changed:
                    if self.bg_tasks_count == 0:
                        if not getattr(self, 'files_data', None):
                            callback_fn = lambda lks=locks: self.refresh_file_list(preloaded_locks=lks)
                        else:
                            callback_fn = lambda lks=locks: self._apply_locks_to_files_data(lks)

                self.task_queue.put(('sw_status', status_data, callback_fn))
                
                # 6. Save current set for next iteration
                self.last_open_files = current_open_files
                
            except Exception as e:
                print(f"Error in SolidWorks background monitor loop: {e}")
                
            # Dynamic polling interval: 3.0 seconds if SolidWorks is running, 6.0 seconds if not.
            poll_interval = 3.0 if (self.sw_service._get_sw_app() is not None) else 6.0
            threading.Event().wait(poll_interval)

    def on_close(self):
        """Handle window close (X button) — offer to upload Modified files before exiting."""
        if getattr(self, 'is_closing', False):
            return
        self.is_closing = True

        # Check if this is a Git repository
        if not self.git_service.is_git_repo():
            if hasattr(self, "bg_diff_worker"):
                self.bg_diff_worker.stop()
            self.destroy()
            return

        # Count Modified/New/Deleted files from cached files_data
        modified_count = 0
        if getattr(self, 'files_data', None):
            for f in self.files_data:
                if f.get('status') in ('modified', 'untracked', 'deleted'):
                    modified_count += 1

        if modified_count == 0:
            if hasattr(self, "bg_diff_worker"):
                self.bg_diff_worker.stop()
            self.destroy()
            return

        # There are Modified files — show the upload confirmation dialog
        self.is_closing = False
        dialog = ExitUploadDialog(self, modified_count)
        self.wait_window(dialog)

        if dialog.result == "upload":
            self.is_closing = True
            if hasattr(self, "bg_diff_worker"):
                self.bg_diff_worker.stop()
            self._force_upload_on_exit()
        else:
            self.is_closing = True
            if hasattr(self, "bg_diff_worker"):
                self.bg_diff_worker.stop()
            self.destroy()

    def _force_upload_on_exit(self):
        """Upload all changes with a forced commit message, then close the app."""
        def run():
            self.increment_tasks()
            try:
                # 1. Get all changed files via git status --porcelain
                all_changed = []
                try:
                    status_out = self.git_service._run_lfs_cmd(["git", "-c", "core.quotepath=false", "status", "--porcelain", "-u"])
                    for line in status_out.splitlines():
                        if len(line) >= 3:
                            status_code = line[:2]
                            filepath = line[3:].strip().replace("\\", "/")
                            if (status_code.startswith("R") or status_code.startswith("C")) and " -> " in filepath:
                                filepath = filepath.split(" -> ", 1)[1].strip()
                            if "\t" in filepath:
                                filepath = filepath.split("\t")[0].replace("\\", "/")
                            if filepath.startswith('"') and filepath.endswith('"'):
                                filepath = filepath[1:-1]
                                try:
                                    import codecs
                                    b, _ = codecs.escape_decode(bytes(filepath, "utf-8"))
                                    filepath = b.decode("utf-8").replace("\\", "/")
                                except Exception:
                                    pass
                            all_changed.append(filepath)
                except Exception as e:
                    print(f"Failed to get repository status on exit: {e}")

                if not all_changed:
                    self.task_queue.put(('callback', None, self.destroy))
                    return

                # .backup/ is app-internal scratch space; never stage it on exit.
                backup_changed = [f for f in all_changed if is_backup_path(f)]
                if backup_changed:
                    all_changed = [f for f in all_changed if not is_backup_path(f)]
                    print(f"Excluded {len(backup_changed)} app-internal .backup file(s) from the exit upload.")

                # 2. Exclude files currently open in SolidWorks
                try:
                    open_docs = self.sw_service.get_all_open_documents()
                except Exception:
                    open_docs = []

                repo_path_norm = os.path.abspath(self.workspace_path).replace("\\", "/")
                current_open_files = set()
                for doc in open_docs:
                    filepath = doc['path']
                    if filepath:
                        filepath_norm = os.path.abspath(filepath).replace("\\", "/")
                        if filepath_norm.lower().startswith(repo_path_norm.lower()):
                            rel_path = filepath_norm[len(repo_path_norm):].strip("/")
                            if rel_path:
                                current_open_files.add(rel_path.lower())

                files_to_stage = [f for f in all_changed if f.lower() not in current_open_files]
                if not files_to_stage:
                    print("All changed files are open in SolidWorks. Skipping upload on exit.")
                    self.task_queue.put(('callback', None, self.destroy))
                    return

                # 3. Exclude files locked by others
                try:
                    locks = self.git_service.get_lfs_locks()
                    locks_lower = {k.lower(): v for k, v in locks.items()}
                    locked_by_others = [f for f in files_to_stage if f.lower() in locks_lower and not locks_lower[f.lower()]['is_ours']]
                    if locked_by_others:
                        files_to_stage = [f for f in files_to_stage if f not in locked_by_others]
                except Exception:
                    pass

                if not files_to_stage:
                    print("No files to upload on exit (all locked by others or open in SolidWorks).")
                    self.task_queue.put(('callback', None, self.destroy))
                    return

                # 4. Stage files (.backup scratch files are always excluded)
                self.git_service.stage_for_commit(files_to_stage, log=self.write_log)

                orig_head = self.git_service.get_branch_tip_commit("HEAD") or "HEAD~1"

                # 5. Commit with forced message
                import git
                name = "SolidWorks Designer"
                email = "designer@example.com"
                try:
                    reader = self.git_service.repo.config_reader()
                    name = reader.get_value("user", "name", default="SolidWorks Designer")
                    email = reader.get_value("user", "email", default="designer@example.com")
                except Exception:
                    pass
                author = git.Actor(name, email)

                try:
                    import git.exc
                    try:
                        self.git_service.repo.index.commit("Forced commit when GIT4SW exit", author=author, committer=author)
                    except git.exc.HookExecutionError as e:
                        if "post-commit" not in str(e):
                            raise
                except Exception as e:
                    print(f"Failed to commit on exit: {e}")
                    self.task_queue.put(('callback', None, self.destroy))
                    return

                # 6. Pull --rebase and push (best effort)
                remote_url = self.git_service.get_remote_url()
                branch = self.git_service.get_current_branch()
                push_succeeded = True

                if remote_url and branch:
                    try:
                        self.git_service._run_lfs_cmd(["git", "pull", "origin", branch, "--rebase"])
                        self.git_service._run_lfs_cmd(["git", "push", "origin", branch])
                    except Exception as e:
                        push_succeeded = False
                        print(f"Failed to sync on exit: {e}")
                        # Abort any in-progress rebase and rollback the local commit
                        try:
                            self.git_service._run_lfs_cmd(["git", "rebase", "--abort"], check=False)
                        except Exception:
                            pass
                        try:
                            self.git_service._run_lfs_cmd(["git", "reset", "--soft", orig_head])
                        except Exception:
                            pass

                # 7. Auto-unlock SW files that were ours (only if push succeeded)
                if push_succeeded:
                    sw_committed = [f for f in files_to_stage if os.path.splitext(f)[1].lower() in ('.sldprt', '.sldasm', '.slddrw')]
                    if sw_committed:
                        try:
                            locks = self.git_service.get_lfs_locks()
                            locks_by_lower = {l_path.lower(): (l_path, info) for l_path, info in locks.items()}
                            to_unlock = []
                            for file_rel_path in sw_committed:
                                match = locks_by_lower.get(file_rel_path.lower())
                                if match and match[1].get('is_ours'):
                                    to_unlock.append(match[0])
                            if to_unlock:
                                unlock_results = self.git_service.batch_unlock_files(to_unlock, max_workers=5)
                                for u_path, u_ok, _ in unlock_results:
                                    if u_ok:
                                        rel_path_lower = u_path.lower().replace("\\", "/")
                                        for f in list(self.files_locked_by_us):
                                            if f.lower() == rel_path_lower:
                                                self.files_locked_by_us.discard(f)
                                                break
                                        for f in list(self.files_manually_locked_by_us):
                                            if f.lower() == rel_path_lower:
                                                self.files_manually_locked_by_us.discard(f)
                                                break
                                        abs_u = os.path.join(self.workspace_path, u_path)
                                        if os.path.exists(abs_u):
                                            try:
                                                os.chmod(abs_u, os.stat(abs_u).st_mode & ~stat.S_IWRITE)
                                            except Exception:
                                                pass
                        except Exception:
                            pass

                self.task_queue.put(('callback', None, self.destroy))
            except Exception as e:
                print(f"Error during forced upload on exit: {e}")
                self.task_queue.put(('callback', None, self.destroy))
            finally:
                self.decrement_tasks()

        threading.Thread(target=run, daemon=True).start()

    def destroy(self):
        self.sw_monitor_active = False
        super().destroy()