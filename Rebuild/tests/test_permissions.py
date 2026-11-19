"""Permission restoration is per conversation and never inherits blanket YOLO."""
from dataclasses import replace
import json
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid
sys.path.insert(0, str(Path(__file__).parents[1]))
from parking.agents import Claude, Codex
from parking.model import Process, Tab, Window
from parking.permissions import launch_flags, label


class PermissionRestoration(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.tab=Tab('fixture','/dev/test','Not policy','codex',str(uuid.uuid4()),self.temp.name,
                     Process(10,'birth','/dev/test','codex'))

    def test_unknown_codex_permissions_override_a_global_yolo_default(self):
        rpc=Mock();rpc.read.return_value=dict(id=self.tab.session_id,cwd=self.tab.cwd)
        with patch.dict('os.environ', {'CODEX_SANDBOX_MODE':'danger-full-access'}):
            launch=Codex(Mock(),rpc).launch(self.tab,str(uuid.uuid4()))
        argv=shlex.split(shlex.split(launch)[2].split(' && exec ',1)[1])
        self.assertEqual(argv,['codex','--sandbox','read-only','--ask-for-approval','on-request','resume',self.tab.session_id])
        self.assertNotIn('--yolo',argv)

    def test_saved_policies_survive_serialization_without_leaking_between_tabs(self):
        first=replace(self.tab,permissions=dict(sandbox='read-only',approval='on-request'))
        second=replace(self.tab,terminal_id='second',session_id=str(uuid.uuid4()),
                       permissions=dict(sandbox='danger-full-access',approval='never'))
        window=Window.decode(json.loads(json.dumps(Window('window',(first,second)).encode())))
        self.assertEqual(launch_flags(window.tabs[0]),['--sandbox','read-only','--ask-for-approval','on-request'])
        self.assertEqual(launch_flags(window.tabs[1]),['--sandbox','danger-full-access','--ask-for-approval','never'])
        self.assertEqual(launch_flags(self.tab),['--sandbox','read-only','--ask-for-approval','on-request'])

    def test_unknown_claude_permissions_resume_in_plan_mode(self):
        tab=replace(self.tab,provider='claude')
        provider=Claude(Mock());provider.saved=Mock()
        launch=provider.launch(tab,str(uuid.uuid4()))
        argv=shlex.split(shlex.split(launch)[2].split(' && exec ',1)[1])
        self.assertEqual(argv,['claude','--permission-mode','plan','--resume',tab.session_id])
        self.assertNotIn('--dangerously-skip-permissions',argv)

    def test_only_that_claude_tabs_saved_mode_is_used(self):
        tab=replace(self.tab,provider='claude',permissions=dict(mode='bypassPermissions'))
        self.assertEqual(launch_flags(tab),['--permission-mode','bypassPermissions'])
        self.assertEqual(launch_flags(replace(tab,permissions={})),['--permission-mode','plan'])

    def test_unknown_or_malformed_policy_never_grants_full_access(self):
        for value in ({'sandbox':{}},{'sandbox':'unknown','approval':'never'},{'mode':{}},{'mode':'future'}):
            self.assertEqual(launch_flags(replace(self.tab,permissions=value)),['--sandbox','read-only','--ask-for-approval','on-request'])
            self.assertEqual(launch_flags(replace(self.tab,provider='claude',permissions=value)),['--permission-mode','plan'])

    def claude_fixture(self, rows, registry_mode=None):
        root=Path(self.temp.name)/'claude';(root/'sessions').mkdir(parents=True);(root/'projects/p').mkdir(parents=True)
        sid=self.tab.session_id
        (root/'sessions/31.json').write_text(json.dumps(dict(pid=31,pidDomain='darwin',kind='interactive',entrypoint='cli',
            procStart='UTC birth',sessionId=sid,cwd=self.temp.name,status='idle',permissionMode=registry_mode)))
        lines=[dict(sessionId=sid,cwd=self.temp.name,type='system')]+rows
        (root/'projects/p'/(sid+'.jsonl')).write_text(''.join(json.dumps(r)+'\n' for r in lines))
        processes=Mock();processes.started_utc.return_value='UTC birth';processes.cwd.return_value=self.temp.name
        live={31:dict(pid=31,ppid=1,tty='/dev/test',executable='/bin/claude',started='birth')}
        return Claude(processes,root).identify(dict(id='t',tty='/dev/test',title='x'),live)

    def test_claude_mode_comes_from_its_own_conversation_record(self):
        sid=self.tab.session_id
        mode=lambda value,session=sid:dict(type='permission-mode',permissionMode=value,sessionId=session)
        tab=self.claude_fixture([mode('plan'),mode('bypassPermissions'),mode('plan',str(uuid.uuid4()))])
        self.assertEqual(tab.permissions,dict(mode='bypassPermissions'))
        self.assertEqual(launch_flags(tab),['--permission-mode','bypassPermissions'])

    def test_claude_latest_mode_wins_and_unfamiliar_modes_save_nothing(self):
        sid=self.tab.session_id
        mode=lambda value:dict(type='permission-mode',permissionMode=value,sessionId=sid)
        self.assertEqual(self.claude_fixture([mode('bypassPermissions'),mode('auto')]).permissions,dict(mode='auto'))

    def test_claude_unfamiliar_or_missing_mode_stays_restricted(self):
        sid=self.tab.session_id
        tab=self.claude_fixture([dict(type='permission-mode',permissionMode='bypassPermissions',sessionId=sid),
                                 dict(type='permission-mode',permissionMode='future-mode',sessionId=sid)])
        self.assertEqual(tab.permissions,{})
        self.assertEqual(launch_flags(tab),['--permission-mode','plan'])

    def test_claude_published_mode_is_preferred_and_old_default_name_is_understood(self):
        sid=self.tab.session_id
        row=dict(type='permission-mode',permissionMode='default',sessionId=sid)
        self.assertEqual(self.claude_fixture([row]).permissions,dict(mode='manual'))

    def test_claude_registry_mode_wins_over_the_transcript(self):
        sid=self.tab.session_id
        row=dict(type='permission-mode',permissionMode='plan',sessionId=sid)
        self.assertEqual(self.claude_fixture([row],registry_mode='acceptEdits').permissions,dict(mode='acceptEdits'))

    def test_claude_mode_is_found_beyond_the_tail_window(self):
        sid=self.tab.session_id
        path=Path(self.temp.name)/'long.jsonl'
        path.write_text(json.dumps(dict(type='permission-mode',permissionMode='auto',sessionId=sid))+'\n'+
                        ''.join(json.dumps(dict(type='assistant',sessionId=sid,pad='x'*200))+'\n' for _ in range(50)))
        self.assertEqual(Claude.recorded_mode(path,sid,tail=512),'auto')
        self.assertIsNone(Claude.recorded_mode(Path(self.temp.name)/'missing.jsonl',sid))

    def codex_store(self, rows):
        import sqlite3
        root=Path(self.temp.name)/'codex';root.mkdir()
        db=sqlite3.connect(root/'state_5.sqlite')
        db.execute('CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT, approval_mode TEXT, sandbox_policy TEXT)')
        db.executemany('INSERT INTO threads VALUES (?,?,?,?)',rows);db.commit();db.close()
        return Codex(Mock(),Mock(),root)

    def test_codex_mode_comes_from_that_exact_thread_and_folder(self):
        full,write,read,odd,other=(str(uuid.uuid4()) for _ in range(5))
        managed=lambda access:json.dumps(dict(type='managed',network='restricted',file_system=dict(type='restricted',
            entries=[dict(access='read',path={}),dict(access=access,path={})])))
        provider=self.codex_store([(full,self.temp.name,'never','{"type":"disabled"}'),
            (write,self.temp.name,'on-request',managed('write')),(read,self.temp.name,'never',managed('read')),
            (odd,self.temp.name,'future','{"type":"disabled"}'),(other,'/another/folder','never','{"type":"disabled"}')])
        self.assertEqual(provider.recorded_permissions(full,self.temp.name),dict(sandbox='danger-full-access',approval='never'))
        self.assertEqual(provider.recorded_permissions(write,self.temp.name),dict(sandbox='workspace-write',approval='on-request'))
        self.assertEqual(provider.recorded_permissions(read,self.temp.name),dict(sandbox='read-only',approval='never'))
        for sid,folder in ((odd,self.temp.name),(other,self.temp.name),(str(uuid.uuid4()),self.temp.name)):
            self.assertEqual(provider.recorded_permissions(sid,folder),{})
        tab=replace(self.tab,permissions=provider.recorded_permissions(full,self.temp.name))
        self.assertEqual(launch_flags(tab),['--sandbox','danger-full-access','--ask-for-approval','never'])

    def test_codex_unreadable_store_or_policy_saves_nothing(self):
        sid=str(uuid.uuid4())
        self.assertEqual(Codex(Mock(),Mock(),Path(self.temp.name)/'absent').recorded_permissions(sid,self.temp.name),{})
        provider=self.codex_store([(sid,self.temp.name,'never','not json'),])
        self.assertEqual(provider.recorded_permissions(sid,self.temp.name),{})

    def test_ui_distinguishes_unknown_permissions_and_saved_full_access(self):
        self.assertIn('Restricted on reopen',label(self.tab))
        self.assertIn('Full access',label(replace(self.tab,permissions=dict(sandbox='danger-full-access',approval='never'))))
