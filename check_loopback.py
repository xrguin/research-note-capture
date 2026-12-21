import os,sys,tempfile,threading,time,subprocess,json,http.client
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import dashboard,gui_actions
os.umask(0o077)
with tempfile.TemporaryDirectory() as home:
    home=str(Path(home).resolve())
    os.environ.update(HOME=home,USERPROFILE=home)
    project=Path(home).resolve()/'Paper bridge'
    project.mkdir()
    cmd,env=gui_actions.desktop.git_command()
    subprocess.run([*cmd,'init','-q','--template=','.'],cwd=project,env=env,check=True)
    allowed={'add','pause','resume','stop','forget','update','start'}
    real=gui_actions.perform
    def local(op,root,**kw):
        assert op in allowed and root==project
        return real(op,root,**kw)
    gui_actions.perform=local
    server=dashboard.create_server(gui_actions,lambda:project)
    t=threading.Thread(target=dashboard.serve,args=(server,lambda url:None),daemon=True)
    t.start()
    def activate(code,expected,origin=None):
        c=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=10)
        c.request('POST','/activate',b'',{'Origin':origin or server.site,'X-Project-Monitor':code,
                                          'Content-Type':'application/json'})
        r=c.getresponse()
        assert r.status==expected,r.status
        assert r.getheader('Referrer-Policy')=='same-origin'
        return json.loads(r.read())
    code=server.session.launch_code
    activate(code,403,"null")
    activate(code,403,"https://other.invalid")
    activate('wrong',403)
    access=activate(code,200)['access']
    assert access and access!=code
    activate(code,403)
    def call(op,expected=200,headers=None,**kwargs):
        c=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=10)
        data={'action':op,**kwargs}
        h={'Origin':server.site,'X-Project-Monitor':access,'Content-Type':'application/json'}
        c.request('POST','/control',json.dumps(data),h | (headers or {}))
        r=c.getresponse()
        assert r.status==expected,(op,r.status,expected)
        assert r.getheader('Access-Control-Allow-Origin') is None and r.getheader('Cache-Control')=='no-store'
        return json.loads(r.read())
    def wait():
        for _ in range(150):
            s=call('status')
            if s['state']=='done':return s
            time.sleep(.08)
        raise TimeoutError()
    for h in [{'Origin':'null'},{'X-Project-Monitor':code},{'Origin':'https://fiction.invalid'},{'X-Project-Monitor':''},{'Host':'invalid.local'},{'Content-Type':'text/plain'}]:
        call('list',403,h)
    assert not call('list')['rows']
    call('add',409,path=str(project),confirmed=True,clients='codex',alias='Paper-bridge')
    # Cancelling never accepts a late pick or grants a reusable handle.
    release=threading.Event()
    inspected=[]
    suggestions=gui_actions.suggestions
    gui_actions.suggestions=lambda path: inspected.append(path) or {}
    server.session.choose=lambda: (release.wait(3),project)[1]
    call('pick',409,path=str(project))
    active=call('pick')
    call('cancel_pick',409,request='stale')
    call('cancel_pick',403,{'Origin':'null'},request=active['request'])
    call('cancel_pick',request=active['request'])
    release.set()
    cancelled=wait()
    assert 'picked' not in cancelled and server.session.pick is None
    assert not inspected and active['request']==cancelled['request']
    gui_actions.suggestions=suggestions
    assert not call('list')['rows']
    call('cancel_pick',409,request=active['request'])
    server.session.choose=lambda:project
    def pick():
        call('pick')
        return wait()['picked']['key']
    def add(key,expected=200,confirmed=True):
        call('add',expected,key=key,confirmed=confirmed,clients='codex',alias='Paper-bridge')
    finished=call('pick')
    late=wait()
    assert late['request']==finished['request']!=cancelled['request']
    call('cancel_pick',409,request=cancelled['request'])
    call('cancel_pick',request=finished['request'])
    assert 'picked' not in call('status') and server.session.pick is None
    add(late['picked']['key'],409)
    add(pick(),409,False)
    key=pick()
    project.rename(project.with_name('other'))
    project.mkdir()
    add(key,409)
    project.rmdir()
    project.with_name('other').rename(project)
    key=pick()
    add(key)
    assert 'message' in (res:=wait()),res
    add(key,409)
    row=call('list')['rows'][0]
    assert row['clients']=='codex' and not row['registered']
    call('share',409,key=row['key'],confirmed=True)
    for op in ('pause','resume','stop','forget'):
        call(op,key=row['key'],confirmed=True)
        assert 'message' in (res:=wait()),res
    assert not call('list')['rows']
    call('close')
    t.join(3)
    print("PASS one-use activation, same-origin policy, rejected null and foreign origins, local-only requests, hostile headers, consent, stale path, single use picker and folder lifecycle")
