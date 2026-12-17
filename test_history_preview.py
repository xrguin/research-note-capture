"""Use disposable homes, a genuine helper installation and invented client logs only."""
from contextlib import closing
import json
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import test_conversation_hooks as fixtures
from test_conversation_hooks import SOURCE, ASK, STOP

TOOL = ROOT / "history_preview.py"
if not TOOL.exists() and ROOT.name == "member_setup":
    TOOL = ROOT / "capture/history_preview.py"
SID = "11111111-2222-4333-8444-555555555555"
SECOND = SID.replace("111", "222")
STAMP = "2020-03-02T10:12:30.010Z"
PRIVATE = "fictional body never printed"


class Preview(unittest.TestCase):
    setUp = fixtures.Hooks.setUp
    command = fixtures.Hooks.command
    handler = fixtures.Hooks.handler
    emit = fixtures.Hooks.emit
    python = fixtures.Hooks.python

    def prepare(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.home = Path(self.env["HOME"])
        self.python(SOURCE,"--install","--register-sender","Paper-Bridge","--include-discussion")
        self.python(SOURCE,"--hooks","enable")
        self.emit("claude", ASK, "Fictional prompt")
        self.emit("claude", STOP, "Fictional reply")
        import re
        self.folder = self.home / ".claude/projects" / re.sub("[^a-zA-Z0-9]", "-", str(self.root))
        self.folder.mkdir(parents=True)
        self.cl = self.folder / (SID+".jsonl")
        self.cx = self.home / ".codex/sessions/2020/03/02" / ("rollout-2020-03-02T10-00-00-"+SID+".jsonl")
        self.cx.parent.mkdir(parents=True)
        self.index = self.home / ".codex/state_5.sqlite"
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("CREATE TABLE threads(id, cwd, rollout_path)")
            db.execute("INSERT INTO threads VALUES(?,?,?)",(SID,str(self.root),str(self.cx)))
            db.execute("INSERT INTO threads VALUES(?,?,?)",(SECOND,str(self.root)+"2",str(self.cx)))
        self.cl_user = dict(type="user",sessionId=SID,cwd=str(self.root),timestamp=STAMP,
                            message=dict(role="user",content=PRIVATE))
        self.cl_answer = dict(type="assistant",sessionId=SID,cwd=str(self.root),timestamp=STAMP,
                              message=dict(role="assistant",stop_reason="end_turn",content=[dict(type="text",text="Done")]))
        self.meta = dict(type="session_meta",payload=dict(cwd=str(self.root),id=SID,source="cli"))
        self.cx_turn = [dict(type="event_msg",timestamp=STAMP,payload=p) for p in [
            dict(type="task_started",turn_id="t1"),dict(type="user_message",message=PRIVATE),
            dict(type="agent_message",message="work in progress"),dict(type="task_complete",turn_id="t1",last_agent_message="Done")]]
        self.write(self.cl,self.cl_user,self.cl_answer)
        self.write(self.cx,self.meta,*self.cx_turn)

    def write(self,path,*rows):
        path.write_text("".join(json.dumps(row)+"\n" for row in rows))

    def run_tool(self, fail=False, cwd=None, project="Paper-Bridge"):
        def files():
            return {str(p):(p.stat().st_mtime_ns,hashlib.sha256(p.read_bytes()).digest())
                    for p in self.home.rglob("*") if p.is_file() and not p.is_symlink()}
        before = files()
        proc = subprocess.run([sys.executable,"-I","-B",str(TOOL),"--counts-only","--project",project],env=self.env,
                              cwd=cwd or self.root,capture_output=True,text=True,timeout=10)
        self.assertEqual(proc.returncode, int(fail),proc.stderr)
        self.assertEqual(before,files())
        for item in (PRIVATE, SID, str(self.root), "Traceback"):
            self.assertNotIn(item,proc.stdout+proc.stderr)
        if fail:
            self.assertEqual(proc.stdout,"")
            self.assertIn("Preview stopped",proc.stderr)
            return
        self.assertEqual(proc.stderr,"")
        return json.loads(proc.stdout)

    def test_before_hooks_existing_and_filtered_turns(self):
        self.prepare()
        later = "2099-03-02T10:12:30.010Z"
        self.write(self.cl, self.cl_user, self.cl_answer,
            dict(self.cl_user,message=dict(role="user",content="[private] hidden")),self.cl_answer,
            dict(self.cl_user,timestamp=later),dict(self.cl_answer,timestamp=later),self.cl_user)
        out = self.run_tool()
        self.assertEqual(out["claude"],dict(status="ok",sessions=1,complete_pairs=2,before_first_hook=1,
                         excluded_pairs=1,incomplete=1,skipped_files=0))
        self.assertEqual(out["codex"],dict(status="ok",sessions=1,complete_pairs=1,before_first_hook=1,
                         excluded_pairs=0,incomplete=0,skipped_files=0))

    def test_ambiguous_folder_and_turn_reject_whole_file(self):
        self.prepare()
        self.write(self.cl,self.cl_user,self.cl_answer,dict(self.cl_user,cwd=str(self.root)+"2"))
        self.cx_turn[-1]["payload"]["turn_id"]="wrong"
        self.write(self.cx,self.meta,*self.cx_turn)
        for row in self.run_tool().values():
            self.assertEqual((row["status"],row["skipped_files"],row["complete_pairs"]),("partial",1,0))

    def test_reject_links_malformed_and_subagents(self):
        self.prepare()
        alt = self.cl.with_suffix(".old")
        self.cl.rename(alt)
        self.cl.symlink_to(alt)
        (self.folder/(SECOND+".jsonl")).write_text('{"type":"user","type":"assistant"}')
        self.meta["payload"]["source"]={"subagent":"review"}
        self.write(self.cx,self.meta,*self.cx_turn)
        out=self.run_tool()
        self.assertEqual([out[c]["skipped_files"] for c in ("claude","codex")],[2,1])
        self.assertTrue(all(not r["complete_pairs"] for r in out.values()))

    def test_missing_index_no_global_fallback_and_tool_content_not_counted(self):
        self.prepare()
        self.index.unlink()
        self.write(self.cl,self.cl_user,dict(self.cl_answer,message=dict(role="assistant",stop_reason="tool_use",content=[])),
                   dict(self.cl_user,message=dict(role="user",content=[dict(type="tool_result")])), self.cl_answer)
        out=self.run_tool()
        self.assertEqual(out["codex"],dict(status="source_unavailable"))
        self.assertEqual(out["claude"]["complete_pairs"],1)
        self.assertEqual(out["claude"]["incomplete"],0)

    def test_reject_wrong_name_and_unselected_project(self):
        self.prepare()
        for project in ["Paper-Boat","paper-bridge"]:
            self.run_tool(fail=True,project=project)
        for project in ["../Paper-Bridge",""]:
            self.python(TOOL,"--counts-only","--project",project,fail=True)
        self.python(TOOL,"--counts-only",fail=True)

    def test_wrong_root_pause_and_sharing_stop(self):
        self.prepare()
        self.run_tool(fail=True,cwd=self.home)
        manage=(".project-monitor/single_user.py","--state",".project-monitor/.research-notes")
        self.python(*manage,"pause")
        self.run_tool(fail=True)
        self.python(*manage,"resume")
        self.python(SOURCE,"--stop-sharing")
        self.run_tool(fail=True)

    def test_archived_codex_final_only_and_missing_hook_boundary(self):
        self.prepare()
        dest = self.home / ".codex/archived_sessions" / self.cx.name
        dest.parent.mkdir()
        self.cx_turn[-1]["payload"]["last_agent_message"]=None
        final=dict(type="response_item",payload=dict(type="message",role="assistant",phase="final_answer",
                   content=[dict(type="output_text",text=PRIVATE)]))
        self.write(dest,self.meta,*self.cx_turn[:-1],final,self.cx_turn[-1])
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("UPDATE threads SET rollout_path=? WHERE id=?",(str(dest),SID))
        with closing(sqlite3.connect(self.root/".project-monitor/conversations.sqlite")) as db, db:
            db.execute("DELETE FROM turns")
        result=self.run_tool()
        self.assertEqual(result["codex"]["complete_pairs"],1)
        self.assertIsNone(result["codex"]["before_first_hook"])
        self.assertIsNone(result["claude"]["before_first_hook"])

    def test_native_file_outside_codex_tree_and_claude_sidechain_excluded(self):
        self.prepare()
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute("UPDATE threads SET rollout_path=? WHERE id=?",(str(self.cl),SID))
        self.write(self.cl,dict(self.cl_user,isSidechain=True),self.cl_answer)
        for result in self.run_tool().values():
            self.assertEqual(result["skipped_files"],1)
            self.assertEqual(result["complete_pairs"],0)


if __name__=="__main__":
    unittest.main()
