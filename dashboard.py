"""Per-launch loopback server. Only the local file picker can introduce a new path."""
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ASSETS = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "application/javascript")}
ACTIONS = {"setup","add","start","pause","resume","stop_sharing","resume_sharing","stop","connect",
           "share","unshare","update","forget","remove","uninstall","retry_chat","keep_chat"}
CLIENTS = ("codex","claude","claude,codex")
DOCUMENT_GRACE = 4
IDLE_TIMEOUT = 1800

def select_folder(cancel=None):
    # The picker is a separate process. Cancel only the child started here.
    if cancel and cancel.is_set():
        return None
    end=time.monotonic()+300
    with subprocess.Popen([sys.executable,"-I","-B",str(HERE/"dashboard.py"),"--picker"],
                          stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as child:
        try:
            while not (cancel and cancel.is_set()):
                if time.monotonic()>=end:
                    raise Problem("The folder picker timed out. Choose Add Project to try again.")
                try:
                    result,_=child.communicate(timeout=.2)
                except subprocess.TimeoutExpired:
                    continue
                if child.returncode:
                    raise Problem("The folder picker could not open. Check Python and Tk in Setup.")
                value=json.loads(result)
                return Path(value) if value else None
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()
    return None

def picker():
    import tkinter as tk
    from tkinter import filedialog
    win = tk.Tk()
    win.withdraw()
    win.attributes("-topmost", True)
    try:
        value = filedialog.askdirectory(parent=win,title="Select one project folder",mustexist=True)
        sys.stdout.buffer.write(json.dumps(str(value) if value else "").encode())
    finally:
        win.destroy()

class Problem(Exception):
    pass

class Session:
    def __init__(self,actions,choose):
        self.api=actions
        self.choose=choose
        self.secret=secrets.token_urlsafe(32)
        # Chrome may keep its initial command line. Never put a reusable
        # dashboard credential there. Redeem the launch code once, promptly.
        self.launch_code=secrets.token_urlsafe(32)
        self.launch_until=time.monotonic()+120
        self.lock=threading.RLock()
        self.cancel=threading.Event()
        self.rows={}
        self.pick=None
        self.task=None
        self.last=time.monotonic()
        self.closing=False
        self.quit=False
        self.review=None
        self.removal=None
        self.removed=False
        self.instance=None
        self.setup_probe=os.environ.pop("PROJECT_MONITOR_SETUP_PROBE","")
        self.documents=set()
        self.detached_documents=set()
        self.document_deadline=None
        if HERE==Path.home()/".project-monitor-gui/runtime":
            import lifecycle_install as app
            self.instance=app.manifest(HERE)["instance"]

    def busy(self):
        return bool(self.task and self.task["state"]=="busy")

    def installation_state(self):
        if not self.instance:
            return "current"
        from lifecycle_install import location, RECEIPT
        try:
            instance=json.loads((location()/RECEIPT).read_bytes())["instance"]
        except (OSError, ValueError, KeyError, TypeError):
            # The runtime can be temporarily absent during a verified swap or rollback.
            return "unavailable"
        if not isinstance(instance,str) or not re.fullmatch("[a-f0-9]{32}",instance):
            return "unavailable"
        return "current" if instance==self.instance else "changed"

    def document_event(self, data):
        op=data["action"]
        document=data.get("document")
        if (set(data)!={"action","document"} or not isinstance(document,str) or
                not re.fullmatch("[a-f0-9]{32}",document)):
            raise Problem("Invalid dashboard document.")
        now=time.monotonic()
        if op=="detach_document":
            if document in self.detached_documents:
                return {}
            self.detached_documents.add(document)
            self.documents.discard(document)
            self.last=now
            if not self.documents and self.document_deadline is None:
                self.document_deadline=now+DOCUMENT_GRACE
            return {}
        if document in self.detached_documents:
            # pagehide can overtake a still-in-flight attach. Do not resurrect it.
            return {"attached":False}
        if (self.removed or self.installation_state()=="changed" or
                (self.document_deadline is not None and now>=self.document_deadline and not self.busy())):
            raise Problem("The installation changed. Reopen Project Monitor.")
        self.documents.add(document)
        self.document_deadline=None
        self.last=now
        return {"attached":True}

    def should_stop(self):
        with self.lock:
            if self.quit:
                return True
            if self.closing:
                # Explicit Quit must finish its HTTP response before exiting.
                return False
            now=time.monotonic()
            if self.busy():
                return False
            if (self.launch_code and now>=self.launch_until or
                    self.document_deadline is not None and now>=self.document_deadline or
                    self.installation_state()=="changed" or now-self.last>IDLE_TIMEOUT):
                self.closing=True
                self.quit=True
                return True
            return False

    def refresh(self):
        fresh={}
        result=[]
        for row in self.api.list_folders():
            root=Path(row["path"])
            # Handles do not encode a path or let a client substitute a directory.
            key=next((k for k,v in self.rows.items() if v==root),None) or secrets.token_hex(16)
            fresh[key]=root
            result.append(dict(row,key=key))
        from lifecycle import snapshot
        self.removal=None
        self.review=(secrets.token_hex(16),snapshot(result))
        self.rows=fresh
        return result

    def pairing(self,value):
        with self.lock:
            if value is None:
                self.task.pop("pair",None)
                self.task.update(enrolling=True)
            if self.cancel.is_set():
                raise Problem("Connection cancelled.")
            self.task.update(pair=value)

    def run(self,op,root,opts):
        result={}
        try:
            if op=="pick":
                chosen=self.choose(self.cancel) if self.choose is select_folder else self.choose()
                if chosen is not None and not self.cancel.is_set():
                    if (not chosen.is_absolute() or not chosen.is_dir() or chosen.resolve()!=chosen or
                            chosen in (HERE,Path.home(),chosen.parent) or chosen in HERE.parents or HERE in chosen.parents):
                        raise Problem("Choose a dedicated project folder outside the application directory.")
                    info=chosen.stat()
                    key=secrets.token_hex(16)
                    picked={"key":key,"path":str(chosen),"name":chosen.name}
                    if hasattr(self.api, "suggestions") and not self.cancel.is_set():
                        picked.update(self.api.suggestions(chosen))
                    with self.lock:
                        if not self.cancel.is_set():
                            self.pick=(key,chosen,info)
                            result["picked"]=picked
            else:
                # Task Scheduler runs on this worker thread, not the desktop main thread.
                if op in ("setup","connect","remove","uninstall") and sys.platform=="win32":
                    import pythoncom
                    pythoncom.CoInitialize()
                    try:
                        result["message"]=self.api.perform(op,root,**opts)
                    finally:
                        pythoncom.CoUninitialize()
                else:
                    result["message"]=self.api.perform(op,root,**opts) or "Folder updated."
        except (self.api.GuiError,Problem) as e:
            result={"error":str(e)}
        except (Exception,SystemExit):
            result={"error":("The folder picker could not open. Check the desktop prerequisites and try again."
                             if op=="pick" else "The operation could not finish. Refresh to check the folder before retrying.")}
        finally:
            with self.lock:
                if op=="pick" and self.cancel.is_set():
                    self.pick=None
                    result={"message":"Folder selection cancelled. Nothing was added."}
                if op=="pick":
                    result.update(action="pick",request=self.task["request"])
                if op=="uninstall" and "message" in result:
                    self.removed=True
                    result["uninstalled"]=True
                self.task={"state":"done",**result}

    def handle(self,data):
        if type(data) is not dict or type(data.get("action")) is not str:
            raise Problem("Invalid operation.")
        op=data["action"]
        with self.lock:
            if self.closing:
                raise Problem("Dashboard is closing.")
            if op in ("attach_document","detach_document"):
                return self.document_event(data)
            self.last=time.monotonic()
            if op=="status":
                return self.task or {"state":"idle"}
            if op=="cancel_pick":
                if (set(data)!={"action","request"} or not self.task or
                        self.task.get("action")!="pick" or
                        (self.task.get("state")!="busy" and not (self.pick and self.task.get("picked")))
                        or self.task.get("request")!=data["request"]):
                    raise Problem("No matching folder selection is open.")
                self.cancel.set()
                self.pick=None
                self.task.pop("picked",None)
                return {}
            if op=="cancel" and self.task and self.task.get("pair"):
                self.cancel.set()
                self.task.pop("pair",None)
                return {}
            if self.busy():
                raise Problem("Wait for the current operation to finish.")
            if op=="close":
                self.closing=True
                return {}
            if self.removed:
                raise Problem("Project Monitor has been uninstalled. Close this tab.")
            state=self.installation_state()
            if state=="changed":
                raise Problem("The installation changed. Reopen Project Monitor.")
            if state=="unavailable":
                raise Problem("The installation is temporarily unavailable. Wait and refresh.")
            if self.instance:
                from lifecycle_install import location
                if (location().parent/".upgrading").exists() and op not in ("list","ready"):
                    raise Problem("Setup is verifying this installation. Try again in a moment.")
            if op=="list":
                return {"rows":self.refresh(),"platform":sys.platform,"review":self.review[0],
                        "setupProbe":bool(self.setup_probe)}
            if op=="ready":
                if (set(data)!={"action"} or not self.setup_probe or not self.instance or
                        not self.review or self.removed):
                    raise Problem("Setup confirmation is unavailable.")
                import setup_desktop
                setup_desktop.confirm_ready(self.instance,self.setup_probe)
                self.setup_probe=""
                return {}
            if op not in ACTIONS|{"pick","preview_removal"}:
                raise Problem("Unknown operation.")
            key=data.get("key","")
            if not isinstance(key,str):
                raise Problem("Invalid selection.")
            opts={}
            root=None
            if op=="preview_removal":
                self.removal=None
                if (set(data)!={"action","key","review","whole"} or type(data["whole"]) is not bool
                        or not self.review or data["review"]!=self.review[0]
                        or (key!="" if data["whole"] else key not in self.rows)):
                    raise Problem("Refresh the folder list and review removal again.")
                from lifecycle import preview_removal
                try:
                    if sys.platform=="win32" and data["whole"]:
                        import pythoncom
                        pythoncom.CoInitialize()
                        try:
                            plan=preview_removal(None,expected=self.review[1],whole=True)
                        finally:
                            pythoncom.CoUninitialize()
                    else:
                        plan=preview_removal(self.rows.get(key),expected=self.review[1],whole=data["whole"])
                except self.api.GuiError:
                    raise
                except Exception:
                    raise Problem("Cannot verify local records or app files. Check that all previously selected folders are available and refresh.") from None
                token=secrets.token_hex(24)
                self.removal=(token,key,data["whole"],plan)
                return dict(approval=token,paths=plan["paths"],
                            **{k:{n:v for n,v in plan[k].items() if not n.endswith("stamp")} for k in ("history","assets")})
            if op in ("remove","uninstall"):
                whole=op=="uninstall"
                required={"action","confirmed","review","purge","phrase"} | ({"clear"} if whole else {"key"})
                if data.get("purge") is True:
                    required.add("approval")
                if (set(data)!=required or data.get("confirmed") is not True or not self.review or
                        data["review"]!=self.review[0] or type(data["purge"]) is not bool or
                        type(data.get("clear",False)) is not bool or
                        data["phrase"]!=("UNINSTALL" if whole else "REMOVE")):
                    raise Problem("Review the current list and confirm removal.")
                if not whole:
                    root=self.rows.get(key)
                    if not root:
                        raise Problem("Select the project again.")
                if whole and not (data["clear"] and data["purge"]):
                    raise Problem("Review the uninstall preview first.")
                if data["purge"]:
                    if not self.removal or self.removal[:3]!=(data["approval"],key,whole):
                        raise Problem("Review the current deletion counts before confirming.")
                    opts["approval"]=self.removal[3]
                self.removal=None
                opts.update(expected=self.review[1],purge=data["purge"],clear=data.get("clear",False))
                self.review=None
                self.pick=None
            elif op=="pick":
                if set(data)!={"action"}:
                    raise Problem("Open the local folder picker.")
                self.cancel=threading.Event()
                self.pick=None
            elif op in ("add","setup"):
                if not self.pick or self.pick[0]!=key:
                    raise Problem("Choose the folder again.")
                _,root,info=self.pick
                self.pick=None
                if root.resolve()!=root or not os.path.samestat(info,root.stat()):
                    raise Problem("The folder changed. Select it again.")
                import re
                alias=data.get("alias")
                if not isinstance(alias,str) or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,39}",alias):
                    raise Problem("Use a project ID of up to 40 letters, digits, underscores or dashes.")
                opts["alias"]=alias
            else:
                root=self.rows.get(key)
                if not root:
                    raise Problem("Refresh and select an authorized folder.")
            if op!="pick" and data.get("confirmed") is not True:
                raise Problem("Review this change first.")
            if op in ("setup","add","start","share"):
                if data.get("clients") not in CLIENTS:
                    raise Problem("Choose a recording client.")
                opts["clients"]=data["clients"]
            if op=="setup":
                if (set(data)!={"action","key","clients","alias","confirmed","match","share"}
                        or type(data["share"]) is not bool or type(data["match"]) is not bool):
                    raise Problem("Review chat sharing and repository grouping for this folder.")
                opts["share"]=data["share"]
            if op in ("retry_chat","keep_chat"):
                if set(data)!={"action","key","chat","confirmed"} or type(data["chat"]) is not int:
                    raise Problem("Choose a chat from the list.")
                opts["chat"]=data["chat"]
            if op in ("connect","setup"):
                self.cancel=threading.Event()
                opts.update(origin="https://project-monitor-inbox.xrhek.workers.dev",match=data.get("match") is True,pairing=self.pairing,cancel=self.cancel)
            self.task={"state":"busy","action":op}
            if op=="pick":
                self.task["request"]=secrets.token_hex(16)
            threading.Thread(target=self.run,args=(op,root,opts),daemon=True).start()
            return dict(self.task)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def send(self,status,body,mime="application/json"):
        if not isinstance(body,bytes):
            body=json.dumps(body,ensure_ascii=True).encode()
        self.send_response(status)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Referrer-Policy","same-origin")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Cross-Origin-Opener-Policy","same-origin")
        self.send_header("Cross-Origin-Resource-Policy","same-origin")
        self.send_header("Content-Security-Policy","default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header("Content-Length",str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def valid_host(self):
        return self.headers.get_all("Host")==[self.server.site[7:]]

    def do_GET(self):
        if not self.valid_host() or self.path not in ASSETS:
            return self.send(404,{})
        if self.server.session.removed:
            return self.send(410,{})
        name,mime=ASSETS[self.path]
        self.send(200,(HERE/name).read_bytes(),mime)

    def do_POST(self):
        session=self.server.session
        key=self.headers.get("X-Project-Monitor","").encode()
        if (not self.valid_host() or self.path not in ("/control","/activate")
            or self.headers.get_all("Origin")!=[self.server.site]
            or self.headers.get_all("Content-Type")!=["application/json"]
            or self.headers.get_all("Transfer-Encoding") or len(self.headers.get_all("X-Project-Monitor",[]))!=1):
            return self.send(403,{})
        if self.path=="/activate":
            with session.lock:
                if (self.headers.get_all("Content-Length")!=["0"] or not session.launch_code
                    or time.monotonic()>=session.launch_until or session.closing or session.removed
                    or not hmac.compare_digest(key,session.launch_code.encode())):
                    return self.send(403,{})
                session.launch_code=None
            return self.send(200,{"access":session.secret})
        if not hmac.compare_digest(key,session.secret.encode()):
            return self.send(403,{})
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=2048 or len(self.headers.get_all("Content-Length"))!=1:
                return self.send(400,{})
            data=json.loads(self.rfile.read(n))
            result=session.handle(data)
        except (Problem,session.api.GuiError) as exc:
            return self.send(409,{"error":str(exc)})
        except Exception:
            return self.send(400,{"error":"The folder state is unavailable. Try refreshing."})
        # A daemon request thread must finish the close reply before main can exit.
        # The closing flag already excludes new work under the session lock.
        try:
            self.send(200,result)
            if data["action"]=="close":
                self.wfile.flush()
        finally:
            if data["action"]=="close" or (data["action"]=="status" and result.get("uninstalled")):
                session.quit=True

def create_server(api, choose=select_folder):
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    server.site="http://127.0.0.1:"+str(server.server_port)
    server.session=Session(api,choose)
    server.timeout=1
    return server

def serve(server,opener):
    session=server.session
    with server:
        opener(server.site+"/#"+session.launch_code)
        while not session.should_stop():
            server.handle_request()
        session.cancel.set()

if __name__=="__main__":
    os.umask(0o077)
    if sys.argv[1:]==["--picker"]:
        picker()
    else:
        try:
            import chrome_launch
            import setup_desktop
            system=setup_desktop.native_platform()
            # Windows will not remove an application directory held as a
            # working directory. Use a stable location for idle dashboards.
            os.chdir(Path.home())
            if system=="mac" and not sys.argv[1:]:
                # Allow another Finder double click even while a previous
                # browser window is open or has been closed without Quit.
                subprocess.Popen([sys.executable,"-I","-B",str(HERE/"dashboard.py"),"--serve"],
                    stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                    close_fds=True,start_new_session=True)
            else:
                import gui_actions
                serve(create_server(gui_actions),lambda url: chrome_launch.open_chrome(url,system))
        except Exception as error:
            from tkinter import messagebox
            detail=str(error) if "chrome_launch" in globals() and isinstance(error,chrome_launch.ChromeLaunchError) else (
                "Could not start the local dashboard. Run the verified Setup prompt to check this installation.")
            messagebox.showerror("Project Monitor", detail)
