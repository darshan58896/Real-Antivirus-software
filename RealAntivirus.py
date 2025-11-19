#!/usr/bin/env python3
"""
av_gui_frontend.py - GUI frontend for simple_av.py with completion popup & quarantine manager.

Place this next to simple_av.py (which should expose: gather_files, scan_file, scan_path,
load_signatures, QUARANTINE_DIR_DEFAULT, quarantine_file). Run:

    python av_gui_frontend.py --signatures signatures.json
"""
import argparse
import logging
import queue
import threading
import time
import traceback
from pathlib import Path
from tkinter import Tk, Button, Frame, Label, BooleanVar, StringVar, LEFT, TOP, BOTH, X, Y, RIGHT, filedialog, messagebox, Toplevel, Listbox, SINGLE, END
from tkinter.scrolledtext import ScrolledText
from tkinter.ttk import Progressbar, Checkbutton, Style

# import scanner functions from simple_av (must exist)
try:
    from simple_av import gather_files, scan_file, scan_path, load_signatures, QUARANTINE_DIR_DEFAULT, quarantine_file
except Exception:
    # If simple_av not available, still run GUI but scanning will be simulated
    gather_files = None
    scan_file = None
    scan_path = None
    load_signatures = None
    QUARANTINE_DIR_DEFAULT = Path("quarantine")
    quarantine_file = None

LOG = logging.getLogger("av_gui_frontend")
LOG.setLevel(logging.INFO)
ch = logging.StreamHandler()
ch.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
LOG.addHandler(ch)


class QuarantineManager(Toplevel):
    def __init__(self, parent, quarantine_dir: Path):
        super().__init__(parent)
        self.title("Quarantine Manager")
        self.quarantine_dir = Path(quarantine_dir)
        self.geometry("800x400")
        Label(self, text=f"Quarantine: {self.quarantine_dir}").pack(anchor="w", padx=8, pady=6)
        self.listbox = Listbox(self, selectmode=SINGLE)
        self.listbox.pack(fill=BOTH, expand=True, padx=8, pady=6)

        btn_frame = Frame(self)
        btn_frame.pack(fill=X, padx=8, pady=6)
        Button(btn_frame, text="Restore", command=self.restore_selected).pack(side=LEFT, padx=4)
        Button(btn_frame, text="Delete", command=self.delete_selected).pack(side=LEFT, padx=4)
        Button(btn_frame, text="Restore All", command=self.restore_all).pack(side=RIGHT, padx=4)
        Button(btn_frame, text="Delete All", command=self.delete_all).pack(side=RIGHT, padx=4)

        self.refresh()

    def refresh(self):
        self.listbox.delete(0, END)
        if not self.quarantine_dir.exists():
            return
        # show files in quarantine dir
        for p in sorted(self.quarantine_dir.iterdir()):
            if p.is_file():
                self.listbox.insert(END, str(p.name))

    def selected_path(self):
        sel = self.listbox.curselection()
        if not sel:
            return None
        name = self.listbox.get(sel[0])
        return self.quarantine_dir / name

    def restore_selected(self):
        p = self.selected_path()
        if not p:
            messagebox.showinfo("Restore", "No file selected")
            return
        # attempt to parse original path from filename (our quarantine naming was <origname>_<timestamp>)
        # We will try to restore by asking user for destination if we can't auto-detect.
        orig_name = "_".join(p.name.split("_")[:-1]) or p.name
        dest = filedialog.asksaveasfilename(initialfile=orig_name, title="Restore file to (choose target location)")
        if not dest:
            return
        try:
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            p.replace(dest)
            messagebox.showinfo("Restore", f"Restored to {dest}")
            self.refresh()
        except Exception as e:
            messagebox.showerror("Restore failed", str(e))

    def delete_selected(self):
        p = self.selected_path()
        if not p:
            messagebox.showinfo("Delete", "No file selected")
            return
        if not messagebox.askyesno("Delete", f"Permanently delete {p.name}?"):
            return
        try:
            p.unlink()
            self.refresh()
        except Exception as e:
            messagebox.showerror("Delete failed", str(e))

    def restore_all(self):
        if not messagebox.askyesno("Restore All", "Restore all quarantined files (you will choose destination for each)?"):
            return
        for name in list(self.listbox.get(0, END)):
            p = self.quarantine_dir / name
            if p.exists():
                dest = filedialog.asksaveasfilename(initialfile=name, title=f"Restore {name} to...")
                if dest:
                    try:
                        Path(dest).parent.mkdir(parents=True, exist_ok=True)
                        p.replace(dest)
                    except Exception as e:
                        messagebox.showerror("Restore failed", f"{name}: {e}")
        self.refresh()

    def delete_all(self):
        if not messagebox.askyesno("Delete All", "Permanently delete ALL quarantined files?"):
            return
        for name in list(self.listbox.get(0, END)):
            p = self.quarantine_dir / name
            try:
                if p.exists():
                    p.unlink()
            except Exception as e:
                messagebox.showerror("Delete failed", f"{name}: {e}")
        self.refresh()


class AVGui:
    def __init__(self, master: Tk, sig_path: str):
        self.master = master
        self.master.title("RealAntivirus - GUI Frontend")
        self.sig_path = sig_path

        # state
        self.path_var = StringVar(value=str(Path.cwd()))
        self.mode_file = BooleanVar(value=False)
        self.quarantine_var = BooleanVar(value=True)
        self.aggressive_var = BooleanVar(value=False)
        self.dark_mode = BooleanVar(value=True)
        self._worker = None
        self._log_q = queue.Queue()
        self.quarantine_dir = QUARANTINE_DIR_DEFAULT

        self._build_ui()
        self._apply_theme()
        self._poll_log_queue()

    def _build_ui(self):
        top = Frame(self.master)
        top.pack(side=TOP, fill=X, padx=8, pady=8)
        Button(top, text="Quick Scan", width=14, command=self.quick_scan).pack(side=LEFT, padx=6)
        Button(top, text="Full Scan", width=14, command=self.full_scan).pack(side=LEFT, padx=6)
        Button(top, text="Update Definitions", width=18, command=self.update_defs).pack(side=LEFT, padx=6)
        sel = Frame(self.master)
        sel.pack(fill=X, padx=8, pady=(0, 8))
        Button(sel, text="Select File", command=self.select_file).pack(side=LEFT, padx=4)
        Button(sel, text="Select Folder", command=self.select_folder).pack(side=LEFT, padx=4)
        Button(sel, text="Scan Now", command=self.scan_now).pack(side=LEFT, padx=8)
        Button(sel, text="Show Quarantine", command=self.open_quarantine_manager).pack(side=LEFT, padx=8)

        opts = Frame(self.master)
        opts.pack(fill=X, padx=8, pady=(0, 8))
        Checkbutton(opts, text="Quarantine", variable=self.quarantine_var).pack(side=LEFT, padx=6)
        Checkbutton(opts, text="Aggressive (large files)", variable=self.aggressive_var).pack(side=LEFT, padx=6)
        Checkbutton(opts, text="Dark Mode", variable=self.dark_mode, command=self._apply_theme).pack(side=RIGHT, padx=6)

        path_frame = Frame(self.master)
        path_frame.pack(fill=X, padx=8, pady=(0, 8))
        Label(path_frame, text="Target:").pack(side=LEFT)
        self.path_label = Label(path_frame, textvariable=self.path_var, anchor="w")
        self.path_label.pack(side=LEFT, fill=X, expand=True, padx=6)

        log_frame = Frame(self.master)
        log_frame.pack(fill=BOTH, expand=True, padx=8, pady=(0, 8))
        self.log = ScrolledText(log_frame, height=18, wrap="word")
        self.log.pack(fill=BOTH, expand=True)

        bottom = Frame(self.master)
        bottom.pack(fill=X, padx=8, pady=(0, 8))
        self.progress = Progressbar(bottom, mode="determinate")
        self.progress.pack(side=LEFT, fill=X, expand=True, padx=(0, 8))
        Button(bottom, text="Quarantine All (placeholder)", command=lambda: self.log_msg("Quarantine All pressed (uses scan logic)")).pack(side=RIGHT, padx=4)
        Button(bottom, text="Delete All (placeholder)", command=lambda: self.log_msg("Delete All pressed (placeholder)")).pack(side=RIGHT, padx=4)

    def _apply_theme(self):
        s = Style()
        if self.dark_mode.get():
            self.master.configure(bg="#111214")
            self.log.configure(bg="#0b0d10", fg="#d3d7d9", insertbackground="#ffffff")
            self.path_label.configure(bg="#111214", fg="#d3d7d9")
        else:
            self.master.configure(bg="#f3f5f6")
            self.log.configure(bg="#ffffff", fg="#111111", insertbackground="#000000")
            self.path_label.configure(bg="#f3f5f6", fg="#111111")
        s.theme_use("default")

    def log_msg(self, msg: str):
        self._log_q.put(msg)

    def _poll_log_queue(self):
        try:
            while True:
                msg = self._log_q.get_nowait()
                self.log.insert("end", msg + "\n")
                self.log.see("end")
        except queue.Empty:
            pass
        self.master.after(200, self._poll_log_queue)

    def select_file(self):
        p = filedialog.askopenfilename()
        if p:
            self.path_var.set(p)
            self.mode_file.set(True)
            self.log_msg(f"Selected file: {p}")

    def select_folder(self):
        p = filedialog.askdirectory()
        if p:
            self.path_var.set(p)
            self.mode_file.set(False)
            self.log_msg(f"Selected folder: {p}")

    def quick_scan(self):
        self._do_scan(recursive=False)

    def full_scan(self):
        self._do_scan(recursive=True)

    def scan_now(self):
        self._do_scan(recursive=True)

    def update_defs(self):
        self.log_msg("Updating definitions (placeholder) ...")
        def updater():
            self.log_msg("Checking for updates...")
            time.sleep(1.0)
            self.log_msg("Definitions are up to date (simulated).")
        threading.Thread(target=updater, daemon=True).start()

    def clear_log(self):
        self.log.delete("1.0", "end")
        self.log_msg("Results cleared.")

    def open_quarantine_manager(self):
        QuarantineManager(self.master, self.quarantine_dir)

    def _do_scan(self, recursive: bool):
        if self._worker and self._worker.is_alive():
            self.log_msg("A scan is already running. Please wait.")
            return
        target = Path(self.path_var.get())
        if not target.exists():
            self.log_msg(f"Target does not exist: {target}")
            return
        sigs = set()
        if load_signatures:
            try:
                sigs = load_signatures(self.sig_path)
            except Exception as e:
                self.log_msg(f"Failed to load signatures: {e}")

        args = {
            "target": target,
            "sigs": sigs,
            "recursive": recursive,
            "aggressive": self.aggressive_var.get(),
            "quarantine": self.quarantine_var.get(),
            "quarantine_dir": self.quarantine_dir,
        }
        self.progress["value"] = 0
        self.progress["maximum"] = 100
        self.log_msg(f"Starting scan: {target} (recursive={recursive})")
        self._worker = threading.Thread(target=self._scan_worker, args=(args,), daemon=True)
        self._worker.start()

    def _scan_worker(self, args):
        try:
            target = args["target"]
            sigs = args["sigs"]
            recursive = args["recursive"]
            if gather_files and scan_file:
                files = gather_files(target, recursive=recursive)
                total = max(1, len(files))
                self.progress["maximum"] = total
                self.log_msg(f"Discovered {total} file(s). Beginning scanning...")
                count = 0
                infected_list = []
                suspicious_list = []
                quarantined_count = 0
                for p in files:
                    count += 1
                    status, details = scan_file(p, sigs, aggressive=args["aggressive"])
                    self.log_msg(f"{status.upper()}: {p} -> {details}")
                    if status == "infected":
                        infected_list.append((p, details))
                    elif status == "suspicious":
                        suspicious_list.append((p, details))
                    # If quarantine flag is set, run quarantine on suspicious/infected right away
                    if args["quarantine"] and status in ("infected", "suspicious") and quarantine_file:
                        ok, dest = quarantine_file(p, args["quarantine_dir"])
                        if ok:
                            quarantined_count += 1
                            self.log_msg(f"Quarantined: {p} -> {dest}")
                    self.progress["value"] = count
                # final summary
                self.log_msg("Scan complete.")
                # also call scan_path to ensure any remaining behavior (like final quarantines) runs
                if scan_path:
                    results = scan_path(target, sigs, recursive=recursive, aggressive=args["aggressive"],
                                        quarantine=args["quarantine"], quarantine_dir=args["quarantine_dir"])
                else:
                    results = {"infected": infected_list, "suspicious": suspicious_list}
                infected = len(results.get("infected", []))
                suspicious = len(results.get("suspicious", []))
                # Count quarantined files by listing dir
                qc = 0
                try:
                    qc = len(list(Path(args["quarantine_dir"]).glob("*")))
                except Exception:
                    qc = quarantined_count
                # show completion popup
                self.master.after(50, lambda: self.show_completion_popup(infected, suspicious, qc))
            else:
                # simulator if simple_av not present
                self.log_msg("Scanner not found. Running simulated scan...")
                for i in range(10):
                    time.sleep(0.2)
                    self.log_msg(f"Simulated scanning... {i+1}/10")
                    self.progress["value"] = i + 1
                self.master.after(50, lambda: self.show_completion_popup(0, 0, 0))
        except Exception as e:
            self.log_msg("Scan worker error: " + str(e))
            self.log_msg(traceback.format_exc())
        finally:
            time.sleep(0.1)
            try:
                self.progress["value"] = self.progress["maximum"]
            except Exception:
                pass

    def show_completion_popup(self, infected: int, suspicious: int, quarantined: int):
        msg = f"Scan complete.\n\nInfected: {infected}\nSuspicious: {suspicious}\nQuarantined: {quarantined}\n\nOpen Quarantine Manager?"
        if messagebox.askyesno("Scan Complete", msg):
            self.open_quarantine_manager()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--signatures", default="signatures.json", help="path to signatures.json")
    args = parser.parse_args()
    root = Tk()
    root.geometry("1000x700")
    app = AVGui(root, args.signatures)
    root.mainloop()


if __name__ == "__main__":
    main()