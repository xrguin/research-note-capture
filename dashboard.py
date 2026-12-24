"""The service behind the window of Project Monitor. It opens no port.

It owns the store, the hooks, Git, the network and the keychain, starts window.py as a child and answers its
requests, one JSON object per line. Only the folder dialog of that window can introduce a new path.
"""
import glob
from contextlib import suppress
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import live_feed    # loaded now, because uninstall removes the files of the application
import folder_mode
import daily_line
import figure_days
import research_day
import exchange

VERSION = "24"
ACTIONS = {"setup","add","start","pause","resume","stop_sharing","resume_sharing","stop","connect",
           "share","unshare","update","forget","remove","uninstall","retry_chat","keep_chat",
           "mode","interval","send_now","clear_text","apps"}
CLIENTS = ("claude","codex","antigravity","claude,codex","claude,antigravity","codex,antigravity","claude,codex,antigravity")
# The new actions take exactly these fields, besides `action`, `key` and `confirmed`.
FIELDS = {"mode": {"mode"}, "interval": {"minutes"}, "send_now": set(), "clear_text": {"count"}, "apps": {"clients"}}
MAX_LINE = 1024 * 1024
RAISE, QUIT = "raise", "quit"

class Problem(Exception):
    pass

class Session:
    """Every check of a request. status, cancel, live and open answer while a slow request is worked on."""

    def __init__(self,actions,choose=None,feed=None,research=None):
        self.api=actions
        self.lock=threading.RLock()     # the state below, never held during slow work
        self.serial=threading.RLock()   # one slow request at a time
        self.cancel=threading.Event()
        self.rows={}
        self.listed={}
        self.keys={}
        self.figures={}
        self.issues={}
        self.pick=None
        self.task=None
        self.worker=None
        self.gone=False
        self.closing=False
        self.review=None
        self.removal=None
        self.removed=False
        self.leaving=None
        self.instance=None
        self.feed=feed or live_feed.Feed()
        self.research=research or research_day.Research()
        self.setup_probe=os.environ.pop("PROJECT_MONITOR_SETUP_PROBE","")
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

    def key_of(self,path):
        """Handles do not encode a path or let the window substitute a directory."""
        with self.lock:
            return self.keys.setdefault(str(path),secrets.token_hex(16))

    def refresh(self):
        result=[dict(row,key=self.key_of(row["path"])) for row in self.api.list_folders()]
        from lifecycle import snapshot
        with self.lock:
            self.removal=None
            self.review=(secrets.token_hex(16),snapshot(result))
            self.rows={row["key"]:Path(row["path"]) for row in result}
            self.listed={row["key"]:row for row in result}
            self.issues={row["path"]:row["issue"] for row in result if row.get("issue") and not row.get("protected")}
        return result

    def pairing(self,value):
        with self.lock:
            if value is None:
                self.task.pop("pair",None)
                self.task.update(enrolling=True)
            elif self.gone:
                self.cancel.set()   # nobody is left who could show the code
            if self.cancel.is_set():
                raise Problem("Connection cancelled.")
            self.task.update(pair=value)

    def hang_up(self):
        """The window is gone. An open pairing ends, everything else finishes."""
        with self.lock:
            self.gone=True
            if self.busy() and self.task.get("pair"):
                self.cancel.set()
                self.task.pop("pair",None)

    def finish(self):
        """Wait for the running action."""
        if self.worker:
            self.worker.join()

    def live(self):
        with self.lock:
            if self.removed:
                raise Problem("Project Monitor was uninstalled.")
            issues=dict(self.issues)
        data=self.feed.live(self.key_of,issues)
        if data is None:
            raise Problem("Loading…")
        with self.lock:
            self.figures={folder["key"]:folder["figure"]["path"] for folder in data["folders"] if folder.get("figure")}
        return data

    def research_data(self,data):
        with self.lock:
            if self.removed:
                raise Problem("Project Monitor was uninstalled.")
        if set(data)!={"action","day"} or type(data["day"]) is not str:
            raise Problem("Invalid operation.")
        daily_line.save_all()       # without a connected folder there is no five-minute check to do it
        try:
            return self.research.data(data["day"],self.key_of)
        except ValueError:
            raise Problem("Choose a day.") from None

    def day_target(self,data):
        """selected_figures of a day, or one figure that the page listed."""
        what,key,day=data["what"],data["key"],data.get("day")
        with self.lock:
            root=self.rows.get(key)
        fields={"action","what","key","day"}|({"figure"} if what=="day_figure" else set())
        if set(data)!=fields or not root or not isinstance(day,str):
            raise Problem("Invalid operation.")
        if what=="selected":
            found=research_day.selected_folder(root,day)
        else:
            found=research_day.figure_path(root,day,data["figure"]) if isinstance(data["figure"],str) else None
        if found:
            return found
        raise Problem("It is not there any more.")

    def target(self,data):
        """What to open, only from what this service reported before."""
        if data.get("what") in ("selected","day_figure") and isinstance(data.get("key"),str):
            return self.day_target(data)
        if set(data)!={"action","what","key"} or not isinstance(data["key"],str):
            raise Problem("Invalid operation.")
        what,key=data["what"],data["key"]
        with self.lock:
            root,row,figure=self.rows.get(key),self.listed.get(key),self.figures.get(key)
        if what=="setup":
            return self.api.ORIGIN+"/settings#pair"
        if what=="website":
            if not key:
                return self.api.ORIGIN
            if not root or not (row.get("registered") or row.get("connected")):
                raise Problem("Not on the website")
            entry=self.feed.sources.read(Path.home()/".project-monitor-sender"/"registry.sqlite",
                                         "registry",live_feed.registry_query) or {}
            page=entry.get(str(root),{}).get("workspace","")
            found=row.get("connected") and re.fullmatch("[a-f0-9]{24}",page)
            return self.api.ORIGIN+"/settings"+("#folder-"+page if found else "")
        if what=="folder" and root and root.is_dir():
            return str(root)
        if what=="figure" and figure:
            path=Path(figure)
            if path.is_file() and path.resolve()==path:
                return figure
        raise Problem("It is not there any more.")

    def run(self,op,root,opts):
        result={}
        try:
            if op=="picked":
                chosen=Path(opts["path"])
                if (not chosen.is_absolute() or not chosen.is_dir() or chosen.resolve()!=chosen or
                        chosen in (HERE,Path.home(),chosen.parent) or chosen in HERE.parents or HERE in chosen.parents):
                    raise Problem("Choose another folder.")
                info=chosen.stat()
                key=secrets.token_hex(16)
                picked={"key":key,"path":str(chosen),"name":chosen.name}
                if hasattr(self.api, "suggestions"):
                    picked.update(self.api.suggestions(chosen))
                with self.lock:
                    self.pick=(key,chosen,info)
                result["picked"]=picked
            elif op=="save_figures":
                result["message"]=research_day.save(root,opts["day"],opts["keep"],opts["drop"])
            else:
                # Task Scheduler runs on this worker thread, not the desktop main thread.
                if op in ("setup","connect","remove","uninstall") and sys.platform=="win32":
                    import pythoncom
                    pythoncom.CoInitialize()
                    try:
                        value=self.api.perform(op,root,**opts)
                    finally:
                        pythoncom.CoUninitialize()
                else:
                    value=self.api.perform(op,root,**opts)
                if isinstance(value,dict) and "ask" in value:
                    result["ask"]=value["ask"]
                else:
                    result["message"]=value or "Done"
        except (self.api.GuiError,Problem) as e:
            result={"error":str(e)}
        except (Exception,SystemExit):
            result={"error":("Could not check this folder." if op=="picked" else "It did not finish. Check the folder and try again.")}
        finally:
            if op=="remove" and "message" in result:
                figure_days.remove(research_day.store_of(root))     # waits for a picture that is being made
            with self.lock:
                # A folder that is removed or switched off keeps no copies of other computers.
                if "error" not in result and (op=="remove" or op=="mode" and opts["mode"]=="off"):
                    exchange.drop(root)
                if op=="uninstall" and "message" in result:
                    self.removed=True
                    result["uninstalled"]=True
                self.task={"state":"done",**result}

    def handle(self,data):
        if type(data) is not dict or type(data.get("action")) is not str:
            raise Problem("Invalid operation.")
        op=data["action"]
        if op=="status":
            with self.lock:
                return dict(self.task) if self.task else {"state":"idle"}
        if op=="cancel":
            with self.lock:
                if self.task and self.task.get("pair"):
                    self.cancel.set()
                    self.task.pop("pair",None)
                    return {}
        if op=="live":
            return self.live()
        if op=="research":
            return self.research_data(data)
        if op=="halt":
            return self.halt(data)
        if op=="open":
            target=self.target(data)
            try:
                launch(target)
            except OSError:
                raise Problem("Could not open it.") from None
            return {}
        with self.serial:
            return self.change(data)

    def halt(self,data):
        """Recording and sending of a folder end now, also while an action waits for a slow website.

        The window chooses Off itself as soon as that action is done.
        """
        if set(data)!={"action","key","confirmed"} or data["confirmed"] is not True:
            raise Problem("Review this change first.")
        with self.lock:
            root=self.rows.get(str(data["key"]))
            if not root:
                raise Problem("Refresh and select an authorized folder.")
            if self.busy() and (self.task["action"]=="uninstall" or self.leaving==root):
                raise Problem("Still working. Please wait.")     # the pause could bring files of the folder back
        try:
            folder_mode.halt(root)
        except Exception:
            raise Problem("That did not work. Try again.") from None
        return {}

    def change(self,data):
        op=data["action"]
        with self.lock:
            if self.busy():
                raise Problem("Still working. Please wait.")
            if self.closing:
                raise Problem("Project Monitor is closing.")
            if self.removed:
                raise Problem("Project Monitor was uninstalled.")
        state=self.installation_state()
        if state=="changed":
            raise Problem("The installation changed. Reopen Project Monitor.")
        if state=="unavailable":
            raise Problem("Not available right now. Try again in a moment.")
        if self.instance:
            from lifecycle_install import setup_running
            if op not in ("list","ready") and setup_running():
                raise Problem("Setup is running. Try again in a moment.")
        if op=="list":
            rows=self.refresh()
            return {"rows":rows,"platform":sys.platform,"review":self.review[0],
                    "setupProbe":bool(self.setup_probe),"computer":exchange.computer()}
        if op=="ready":
            if (set(data)!={"action"} or not self.setup_probe or not self.instance or
                    not self.review or self.removed):
                raise Problem("Setup confirmation is unavailable.")
            import setup_desktop
            setup_desktop.confirm_ready(self.instance,self.setup_probe)
            self.setup_probe=""
            return {}
        if op=="computer_name":
            if set(data)!={"action","name","confirmed"} or data["confirmed"] is not True:
                raise Problem("Invalid operation.")
            try:
                return {"message":exchange.set_computer_name(data["name"])}
            except ValueError as error:
                raise Problem(str(error)) from None
        if op not in ACTIONS|{"picked","preview_removal","save_figures"}:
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
                raise Problem("Could not check the local records. Are all folders available?") from None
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
        elif op=="picked":
            if set(data)!={"action","path"} or type(data["path"]) is not str or not data["path"]:
                raise Problem("Choose a folder.")
            self.pick=None
            opts["path"]=data["path"]
        elif op in ("add","setup"):
            if not self.pick or self.pick[0]!=key:
                raise Problem("Choose the folder again.")
            _,root,info=self.pick
            self.pick=None
            if root.resolve()!=root or not os.path.samestat(info,root.stat()):
                raise Problem("The folder changed. Select it again.")
            alias=data.get("alias")
            if not isinstance(alias,str) or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,39}",alias):
                raise Problem("Use a project ID of up to 40 letters, digits, underscores or dashes.")
            opts["alias"]=alias
        else:
            root=self.rows.get(key)
            if not root:
                raise Problem("Refresh and select an authorized folder.")
        if op=="save_figures":
            keep,drop=data.get("keep"),data.get("drop")
            if (set(data)!={"action","key","day","keep","drop"} or type(data["day"]) is not str
                    or type(keep) is not list or type(drop) is not list
                    or len(keep)+len(drop)>20000 or not all(type(item) is str for item in keep+drop)):
                raise Problem("Invalid operation.")
            if str(root) not in {str(shown) for shown,_,_ in self.research.shown()}:
                raise Problem("This folder is off. Nothing saved.")
            opts.update(day=data["day"],keep=keep,drop=drop)
        if op not in ("picked","save_figures") and data.get("confirmed") is not True:
            raise Problem("Review this change first.")
        if op in FIELDS:
            optional={"waiting"} if op=="mode" else set()
            required={"action","key","confirmed"}|FIELDS[op]
            if not required<=set(data)<=required|optional:
                raise Problem("Invalid operation.")
        if op=="mode":
            if data["mode"] not in ("off","summary","chat") or data.get("waiting") not in (None,"send","delete"):
                raise Problem("Choose Off, Summary or Chat.")
            opts.update(mode=data["mode"],waiting=data.get("waiting"))
        if op=="interval":
            if type(data["minutes"]) is not int or not 5<=data["minutes"]<=10080:
                raise Problem("Choose an interval between 5 minutes and 7 days.")
            opts["minutes"]=data["minutes"]
        if op=="clear_text":
            if type(data["count"]) is not int or data["count"]<0:
                raise Problem("Check the number of old chat texts again.")
            opts["count"]=data["count"]
        if op in ("setup","add","start","share","apps"):
            if data.get("clients") not in CLIENTS:
                raise Problem("Choose a recording client.")
            opts["clients"]=data["clients"]
        if op=="setup":
            if set(data)!={"action","key","clients","alias","confirmed","match"} or type(data["match"]) is not bool:
                raise Problem("Review repository grouping for this folder.")
        if op in ("retry_chat","keep_chat"):
            if set(data)!={"action","key","chat","confirmed"} or type(data["chat"]) is not int:
                raise Problem("Choose a chat from the list.")
            opts["chat"]=data["chat"]
        if op in ("connect","setup"):
            self.cancel=threading.Event()
            opts.update(origin=self.api.ORIGIN,match=data.get("match") is True,pairing=self.pairing,cancel=self.cancel)
        with self.lock:
            self.task={"state":"busy","action":op}
            self.leaving=root if op in ("remove","forget") else None
            started=dict(self.task)
            if op=="mode":
                folder_mode.HALTED.discard(root)     # a new choice
        # Not a daemon: the process must not end in the middle of an action.
        self.worker=threading.Thread(target=self.run,args=(op,root,opts),daemon=False)
        self.worker.start()
        return started

def launch(target):
    """Open a folder, a figure or a page with the system's own program."""
    if sys.platform=="win32":
        os.startfile(target)
        return
    program="/usr/bin/open" if sys.platform=="darwin" else shutil.which("xdg-open") or "xdg-open"
    child=subprocess.Popen([program,target],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL,start_new_session=True)
    threading.Thread(target=child.wait,daemon=True).start()

PYTHONS = ("/Library/Frameworks/Python.framework/Versions/*/bin/python3.*",
           "/opt/homebrew/bin/python3.*", "/usr/local/bin/python3.*")
PROBE = "import tkinter;print(tkinter.Tcl().eval('info patchlevel'))"
OLD_TK = (8,6,12)   # this and older lose clicks on macOS

def window_python():
    """(Python, whether its Tk loses clicks). On macOS the installed Python with the newest Tk."""
    if sys.platform!="darwin":
        return sys.executable,False
    found={}
    for path in [sys.executable]+[p for pattern in PYTHONS for p in sorted(glob.glob(pattern))]:
        if path==sys.executable or re.fullmatch(r"python3\.\d+",os.path.basename(path)):
            found.setdefault(os.path.realpath(path),path)
    children=[]
    for path in found.values():
        try:
            children.append((path,subprocess.Popen([path,"-I","-B","-c",PROBE],stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)))
        except OSError:
            pass
    end,best,newest=time.monotonic()+5,sys.executable,()
    for path,child in children:
        try:
            out,_=child.communicate(timeout=max(.01,end-time.monotonic()))
            version=tuple(int(n) for n in re.match(r"(\d+)\.(\d+)\.?(\d*)",out.decode().strip()).groups(default="0") if n)
        except subprocess.TimeoutExpired:
            child.kill()
            child.stdout.close()    # something it started may still hold the pipe
            child.wait()
            continue
        except (AttributeError,ValueError):
            continue    # it has no tkinter
        if child.returncode==0 and version>newest:
            best,newest=path,version
    return best,bool(newest) and newest<=OLD_TK

def window_command():
    """The command of the window and whether to warn about its Tk. Tests replace this.

    Not with -S: Homebrew adds its tkinter through the site module."""
    python,old=window_python()
    return [python,"-I","-B",str(HERE/"window.py")],old

def cache_folder():
    """Outside the folder of the application, so that uninstall accepts what is in there."""
    home=Path.home()
    if sys.platform=="darwin":
        base=home/"Library/Caches"
    else:
        variable,fallback=(("LOCALAPPDATA",home/"AppData/Local") if sys.platform=="win32" else
                           ("XDG_CACHE_HOME",home/".cache"))
        base=Path(os.environ.get(variable,""))
        if not base.is_absolute():
            base=fallback
    return base/"org.projectmonitor.desktop"

def try_lock(path):
    """The open lock file, or None if another process holds it. Setup's marker uses the same lock."""
    from lifecycle_install import try_lock as lock
    return lock(path)

def one_window(folder,probe,patience=None):
    """(go on, lock). A second start brings the first window to the front.

    A start by Setup is never handed to an old window: it asks the old service to end and takes its place.
    """
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    lock=try_lock(folder/"window.lock")
    if lock is None:
        marker=folder/(QUIT if probe else RAISE)
        marker.write_bytes(b"")
        end=time.monotonic()+(patience or (60 if probe else 10))
        while lock is None and time.monotonic()<end:
            time.sleep(.1)
            # The owner removes the marker when its window comes forward. It keeps it while it ends.
            if not probe and not marker.exists():
                return False,None
            lock=try_lock(folder/"window.lock")
            if probe and not marker.exists():
                marker.write_bytes(b"")     # a waiting start took the place and the marker
        if lock is None:
            if probe:
                return True,None    # Setup needs this window, whatever the old one does.
            marker.unlink(missing_ok=True)      # or the old window comes forward much later
            raise Problem("Project Monitor is still finishing. Try again in a minute.")
    for name in (RAISE,QUIT):
        (folder/name).unlink(missing_ok=True)
    return True,lock

def forget_cache(folder):
    figure_days.remove(folder/"figures")
    shutil.rmtree(folder/"exchange",ignore_errors=True)
    for name in ("window.lock",RAISE,QUIT,"computer.json"):
        try:
            (folder/name).unlink(missing_ok=True)
        except OSError:
            pass
    try:
        folder.rmdir()
    except OSError:
        pass

def replaced():
    """Whether Setup runs. It opens a window of its own, so the old one closes without a word."""
    from lifecycle_install import setup_running
    try:
        return setup_running()
    except (OSError,ValueError):
        return False

class Service:
    """The pipe to the window: one reader, one worker for slow requests, one for live."""

    def __init__(self,session,child,folder):
        self.session,self.child,self.folder=session,child,folder
        self.writing=threading.Lock()
        self.work,self.live,self.page=queue.Queue(),queue.Queue(),queue.Queue()
        self.done=threading.Event()
        self.asked=False
        self.closed_by_window=False

    def send(self,message):
        data=json.dumps(message).encode()+b"\n"
        with self.writing:
            try:
                self.child.stdin.write(data)
                self.child.stdin.flush()
            except (OSError,ValueError):
                pass    # the window is gone

    def answer(self,data):
        number=data.pop("id",None)
        try:
            result=self.session.handle(data)
            reply={"id":number,"data":result}
        except (Problem,self.session.api.GuiError,figure_days.Busy) as exc:
            result,reply={},{"id":number,"error":str(exc)}
        except (Exception,SystemExit):
            result,reply={},{"id":number,"error":"The folder state is unavailable. Try refreshing."}
        self.send(reply)
        if data.get("action")=="status" and result.get("uninstalled"):
            self.done.set()     # one more answer after an uninstall, then the end

    def read(self):
        try:
            while line:=self.child.stdout.readline(MAX_LINE+1):
                try:
                    data=json.loads(line) if len(line)<=MAX_LINE else None
                except (ValueError,RecursionError):
                    continue
                if not isinstance(data,dict):
                    continue
                self.asked=True
                action=data.get("action")
                if action in ("status","cancel"):
                    self.answer(data)
                elif action=="open":    # it can read a whole folder
                    threading.Thread(target=self.answer,args=(data,),daemon=True).start()
                else:
                    {"live":self.live,"research":self.page}.get(action,self.work).put(data)
        except (OSError,ValueError):
            pass
        self.closed_by_window=True
        self.session.hang_up()
        self.work.put(None)     # requests that arrived before the end are still carried out

    def serve(self,requests,last=None):
        while (data:=requests.get()) is not None:
            self.answer(data)
        if last:
            last.set()

    def watch(self):
        """Until the window closes, the installed version changes, or Setup asks for the place."""
        while not self.done.wait(.2):
            if self.folder:
                try:
                    if (self.folder/QUIT).exists():
                        return
                    if (self.folder/RAISE).exists() and not self.closed_by_window:
                        self.send({"event":"raise"})
                        (self.folder/RAISE).unlink(missing_ok=True)
                except OSError:
                    pass
            if not self.session.busy() and not self.session.removed and self.session.installation_state()=="changed":
                return

    def run(self,hello):
        self.send({"hello":hello})
        for target,arguments in ((self.read,()),(self.serve,(self.work,self.done)),(self.serve,(self.live,)),(self.serve,(self.page,)),
                (exchange.every_minute,(self.done,lambda:not self.session.busy() and not self.session.removed))):
            threading.Thread(target=target,args=arguments,daemon=True).start()
        self.watch()
        closing=replaced()      # an action can run longer than Setup
        self.session.hang_up()
        if self.closed_by_window:
            try:
                self.child.wait(timeout=5)     # it ended: do not leave it until the action is done
            except subprocess.TimeoutExpired:
                pass
        with self.session.serial:
            self.session.closing=True   # no action starts from here on
            self.session.finish()
            if closing or replaced():
                self.send({"event":"close"})
            with self.writing:
                try:
                    self.child.stdin.close()    # the window sees the end of its pipe
                except OSError:
                    pass

def serve(actions,command=None):
    """Run one window until it ends. False if the first window took this start."""
    probe=os.environ.get("PROJECT_MONITOR_SETUP_PROBE","")
    folder=cache_folder()
    try:
        go,lock=one_window(folder,probe)
    except OSError:
        go,lock=True,None      # no place for the lock: open anyway
    if not go:
        return False
    session=Session(actions)    # takes the probe out of the environment of every child
    with suppress(Exception):   # a marker of a Setup that was cut off would stop Uninstall
        from lifecycle_install import remove_stale_marker
        remove_stale_marker()
    try:
        command,old=command or window_command()
        options=dict(stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,cwd=Path.home())
        if sys.platform=="win32":
            options["creationflags"]=subprocess.CREATE_NO_WINDOW
        child=subprocess.Popen(command,**options)
        service=Service(session,child,folder if lock else None)
        service.run({"version":VERSION,"computer":live_feed.this_computer(),"setup":bool(session.setup_probe),
                     "tk_old":old})
        if not service.asked and child.poll() not in (None,0):
            raise Problem("Could not start the Project Monitor window. Run the verified Setup prompt to check "
                          "this installation.")
    finally:
        if lock:
            lock.close()
        if session.removed:
            forget_cache(folder)     # also from a window without the lock
    return True

if __name__=="__main__":
    previous=os.umask(0o077)
    figure_days.UMASK=previous      # what is saved into a research folder gets the person's own rights
    try:
        import setup_desktop
        system=setup_desktop.native_platform()
        # Windows will not remove an application directory held as a
        # working directory. Use a stable location for the service.
        os.chdir(Path.home())
        if system=="mac" and not sys.argv[1:]:
            # Allow another Finder double click even while a previous
            # window is open: the new process brings that window forward.
            subprocess.Popen([sys.executable,"-I","-B",str(HERE/"dashboard.py"),"--serve"],
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                close_fds=True,start_new_session=True,umask=previous)
        else:
            import gui_actions
            serve(gui_actions)
    except Exception as error:
        from tkinter import messagebox
        detail=str(error) if isinstance(error,Problem) else (
            "Could not start Project Monitor. Run the verified Setup prompt to check this installation.")
        messagebox.showerror("Project Monitor", detail)
