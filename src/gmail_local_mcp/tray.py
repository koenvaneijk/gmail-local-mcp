"""Optional Windows tray: autonomous watch, independent SQLite search window."""
import logging
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from .config import home
from .cli import run_once
from .server import search_mail, open_mail_in_gmail

LOG=logging.getLogger("gmail-local-tray")


def startup_command():
    exe=Path(sys.executable)
    if os.name=="nt" and exe.name.lower()=="python.exe" and (exe.parent/"pythonw.exe").exists():
        exe=exe.parent/"pythonw.exe"
    return f'"{exe}" -m gmail_local_mcp.tray'


def is_startup():
    if os.name!="nt":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            value,_=winreg.QueryValueEx(k,"GmailLocalMCP")
            return value==startup_command()
    except OSError:
        return False


def set_startup(value):
    if os.name!="nt":
        raise RuntimeError("Windows startup registration is only supported on Windows")
    import winreg
    key=r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,key) as k:
        if value:
            winreg.SetValueEx(k,"GmailLocalMCP",0,winreg.REG_SZ,startup_command())
        else:
            try: winreg.DeleteValue(k,"GmailLocalMCP")
            except FileNotFoundError: pass


def search_window(wake):
    """Tk lives entirely on this dedicated UI thread; close hides it."""
    import tkinter as tk
    from tkinter import ttk, messagebox
    root=tk.Tk()
    root.title("Gmail Local Search")
    root.geometry("1000x520")
    root.protocol("WM_DELETE_WINDOW",root.withdraw)
    frame=ttk.Frame(root,padding=12)
    frame.pack(fill="both",expand=True)
    bar=ttk.Frame(frame);bar.pack(fill="x",pady=(0,8))
    query=tk.StringVar()
    entry=ttk.Entry(bar,textvariable=query)
    entry.pack(side="left",fill="x",expand=True)
    result=ttk.Treeview(frame,columns=("date","from","subject","account"),show="headings")
    for col,width in (("date",140),("from",260),("subject",420),("account",180)):
        result.heading(col,text=col.title())
        result.column(col,width=width)
    result.pack(fill="both",expand=True)
    status=tk.StringVar(value="Search the local Gmail index. Double-click to open in Gmail.")
    ttk.Label(frame,textvariable=status).pack(anchor="w",pady=(6,0))
    refs={}
    def execute():
        result.delete(*result.get_children());refs.clear()
        try:
            from datetime import datetime
            hits=search_mail(query.get(),limit=100)["results"]
            for i,msg in enumerate(hits):
                from datetime import datetime
                date=datetime.fromisoformat(msg["date_utc"]).strftime("%Y-%m-%d %H:%M")
                iid=str(i)
                result.insert("", "end",iid=iid,values=(date,msg["from"],msg["subject"],msg["account"]))
                refs[iid]=msg["ref"]
            status.set(f"{len(hits)} result(s); showing first 100. Double-click to open.")
        except Exception as exc:
            status.set(str(exc))
    def open_selected(_event=None):
        selected=result.selection()
        if selected:
            try:
                response=open_mail_in_gmail(refs[selected[0]])
                if "error" in response: messagebox.showerror("Gmail",response["error"])
            except Exception as exc:
                messagebox.showerror("Gmail",str(exc))
    ttk.Button(bar,text="Search",command=execute).pack(side="left",padx=(8,0))
    entry.bind("<Return>",lambda e:execute())
    result.bind("<Double-1>",open_selected)
    def poll():
        if wake.is_set():
            wake.clear()
            root.deiconify();root.lift();entry.focus_set()
        root.after(300,poll)
    poll()
    root.mainloop()


def icon_image():
    from PIL import Image,ImageDraw
    im=Image.new("RGB",(64,64),"#f7f9fc")
    d=ImageDraw.Draw(im)
    d.rounded_rectangle((4,12,60,53),radius=8,fill="#2563eb")
    d.line([(8,17),(32,37),(56,17)],fill="white",width=5)
    return im


def main():
    from filelock import FileLock,Timeout
    import pystray
    from pystray import Menu,MenuItem
    home().mkdir(parents=True,exist_ok=True)
    logging.basicConfig(filename=home()/"tray.log",level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s")
    lock=FileLock(str(home()/"tray.lock"),timeout=0)
    try:
        lock.acquire(timeout=0)
    except Timeout:
        return
    stop=threading.Event()
    wake=threading.Event()
    search_wake=threading.Event()
    paused=threading.Event()
    last={"message":"Not yet synchronized"}
    try:
        def worker():
            while not stop.is_set():
                if not paused.is_set():
                    try:
                        result=run_once()
                        last["message"]="Last sync OK: "+time.strftime("%H:%M")
                        LOG.info("Sync finished: %s",result)
                    except Exception:
                        last["message"]="Sync failed (see tray.log)"
                        LOG.exception("Sync failed")
                wake.wait(900)
                wake.clear()
        threading.Thread(target=worker,name="gmail-sync",daemon=True).start()
        def show_search(icon,item):
            if not hasattr(show_search,"started"):
                show_search.started=True
                threading.Thread(target=search_window,args=(search_wake,),name="gmail-search",daemon=True).start()
            search_wake.set()
        def toggle(icon,item):
            if paused.is_set():
                paused.clear();wake.set()
            else:
                paused.set()
            icon.update_menu()
        def toggle_start(icon,item):
            try:set_startup(not is_startup())
            except Exception:LOG.exception("Windows startup registration failed")
            icon.update_menu()
        def shutdown(icon,item):
            stop.set();wake.set();icon.stop()
        tray=pystray.Icon("gmail-local-mcp",icon_image(),"Gmail Local Search",
            Menu(
                MenuItem("Search emails...",show_search,default=True),
                MenuItem("Sync now",lambda i,x:wake.set()),
                MenuItem("Pause sync",toggle,checked=lambda i:paused.is_set()),
                MenuItem("Start with Windows",toggle_start,checked=lambda i:is_startup()),
                MenuItem("Open Gmail",lambda i,x:webbrowser.open("https://mail.google.com/")),
                MenuItem("Quit",shutdown),
            ))
        tray.run()
    finally:
        stop.set();wake.set()
        lock.release()

if __name__=="__main__":
    main()
