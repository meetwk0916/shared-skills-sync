"""Black-box CLI tests against real local commits and recorded GitHub-shaped responses."""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sandbox import isolated_env

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def manifest(description):
    return f"---\nname: demo\ndescription: {description}\n---\n"


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.repo = self.home / 'repo'
        self.repo.mkdir()
        self.dest = self.home / '.agents/skills/demo'
        self.lock = self.home / '.agents/.skill-lock.json'
        self.env = isolated_env(self.home)
        self.env['PATH'] = tmp.name + os.pathsep + os.environ['PATH']
        stub = self.home / 'gh'
        stub.write_text('#!/bin/sh\nexec "' + sys.executable + '" "$HOME/api.py" "$@"\n')
        stub.chmod(0o755)
        (self.home / 'gh.cmd').write_text(f'@"{sys.executable}" "%USERPROFILE%\\api.py" %*\n')
        (self.home / 'api.py').write_text("""
import json, sys
from pathlib import Path
api = json.loads((Path.home() / 'responses').read_text())
path = sys.argv[-1].split('?')[0].split('owner/demo')[-1]
if path == '/tags' and 'page=2' in sys.argv:
    path = '/tags2'
if path in api and api[path] is None:
    sys.exit('HTTP 404')
if api.get(path) == 'unreachable':
    sys.exit('HTTP 503')
print(json.dumps(api[path]))
""")
        self.git('init', '-q', '-b', 'main')

    def git(self, *args):
        return subprocess.check_output(['git', '-c', 'user.name=Test', '-c',
            'user.email=test@example.invalid', *args], cwd=self.repo, env=self.env, text=True).strip()

    def publish(self, *tags):
        self.git('add', '-A')
        self.git('commit', '-qm', 'fixture')
        api = {'': {'default_branch': 'main'}, '/tags': [{'name': t} for t in tags],
               '/releases/latest': {}, '/compare/' + (tags[0] if tags else '') + '...main': {}}
        for tag in tags:
            if tag != 'v1':
                self.git('tag', '-f', tag)
        for ref in ('main', *tags):
            entries = []
            for line in self.git('ls-tree', '-rt', ref).splitlines():
                _, kind, sha, path = line.split(None, 3)
                entries.append(dict(type=kind, sha=sha, path=path))
                if path.endswith('SKILL.md'):
                    encoded = base64.b64encode(self.git('show', sha).encode()).decode()
                    api['/git/blobs/' + sha] = dict(encoding='base64', content=encoded)
            tree = self.git('rev-parse', ref+'^{tree}')
            revision = self.git('rev-parse', ref)
            api['/commits/' + ref] = dict(sha=revision, commit=dict(tree=dict(sha=tree)))
            api['/git/trees/' + ref] = dict(tree=entries, sha=revision)
            api['/git/trees/' + tree] = dict(tree=entries, sha=tree)
        if 'v1' in tags and len(tags) > 1:
            old = api['/commits/v1']['sha']
            new = api['/commits/' + tags[0]]['sha']
            api[f'/compare/{old}...{new}'] = dict(status='ahead')
            api[f'/compare/{new}...{old}'] = dict(status='behind')
            api['/compare/v1...main'] = {}
        (self.home / 'responses').write_text(json.dumps(api))

    def change_api(self, changes):
        path = self.home / 'responses'
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))

    def fixture(self, root=False):
        self.src = self.repo if root else self.repo / 'demo'
        self.src.mkdir(exist_ok=True)
        (self.src / 'SKILL.md').write_text(manifest('original'))
        (self.src / 'stale').touch()
        self.publish()
        self.git('tag', 'v1')
        shutil.copytree(self.src, self.dest, ignore=shutil.ignore_patterns('.git'))
        self.tree = 'HEAD:' + ('' if root else 'demo')
        self.save(dict(source='owner/demo', sourceUrl=self.repo.as_uri(), ref='v1',
                       skillPath='SKILL.md' if root else 'demo/SKILL.md',
                       skillFolderHash=self.git('rev-parse', self.tree)))
        (self.src / 'stale').unlink()
        (self.src / 'SKILL.md').write_text(manifest('current'))
        self.publish('v2', 'v1')

    def save(self, meta):
        self.lock.write_text(json.dumps({'skills': {'demo': meta}}))

    def meta(self):
        return json.loads(self.lock.read_text())['skills']['demo']

    def cli(self, *args, code=0):
        script = 'compare.py' if not args or args[0] in ('--offline', '--json') else 'sync.py'
        result = subprocess.run([sys.executable, str(SCRIPTS / script), *args],
                                env=self.env, text=True, capture_output=True)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def newer_install(self):
        self.fixture()
        shutil.rmtree(self.dest)
        shutil.copytree(self.src, self.dest)
        self.save(dict(self.meta(), ref='v2', skillFolderHash=self.git('rev-parse', self.tree)))
        self.change_api({'/releases/latest': dict(tag_name='v1')})

    def check_direction(self, verdict, reason):
        result = self.cli('--json', code=1)
        human, data = result.split('\n[', 1)
        row, = json.loads('[' + data)
        self.assertEqual(row['verdict'], verdict)
        self.assertIn(verdict.upper(), human)
        self.assertIn(reason, row['note'])
        self.assertIn(row['note'], human)

    def test_version_ahead(self):
        self.newer_install()
        self.check_direction('ahead', 'v2 is newer than target v1')

    def install_state(self):
        return self.lock.read_bytes(), {p.name: p.read_bytes() for p in self.dest.iterdir()}

    def test_version_automatic(self):
        self.newer_install()
        before = self.install_state()
        result = self.cli('upgrade', '--all-behind')
        self.assertEqual(self.install_state(), before)
        self.assertIn('ahead', result)
        self.assertIn('newer than target v1', result)
        preview = self.cli('upgrade', '--all-behind', '--dry-run')
        self.assertIn('newer than target v1', preview)
        self.assertEqual(self.install_state(), before)

    def test_version_explicit(self):
        self.newer_install()
        before = self.install_state()
        for options in ([], ['--force']):
            result = self.cli('upgrade', 'demo', *options, code=1)
            self.assertIn('ahead', result)
            self.assertEqual(self.install_state(), before)

    def history_case(self, comparison):
        self.fixture()
        base = self.git('rev-parse', 'v1')
        head = self.git('rev-parse', 'v2')
        self.change_api({f'/compare/{base}...{head}': comparison})

    def check_unknown(self, reason):
        before = self.install_state()
        self.check_direction('unknown', reason)
        self.assertIn(reason, self.cli('upgrade', '--all-behind'))
        self.assertIn(reason, self.cli('upgrade', 'demo', '--force', code=1))
        self.assertEqual(self.install_state(), before)

    def test_version_diverged(self):
        self.history_case(dict(status='diverged'))
        self.check_unknown('diverged')

    def test_version_unavailable(self):
        self.history_case(None)
        self.check_unknown('history unavailable')

    def test_version_failure(self):
        self.history_case('failure')
        before = self.install_state()
        for args in (['--json'], ['upgrade', '--all-behind']):
            result = self.cli(*args, code=2)
            self.assertIn('upstream unreadable', result)
            self.assertNotIn('verdict', result)
            self.assertNotIn('BEHIND', result)
        self.assertEqual(self.install_state(), before)

    def test_version_moved(self):
        self.fixture()
        self.change_api({'/commits/v1': json.loads((self.home / 'responses').read_text())['/commits/v2']})
        self.check_unknown('v1 no longer matches')

    def test_version_pagination(self):
        self.fixture()
        api = json.loads((self.home / 'responses').read_text())
        tags = [{'name': 'v2'}] + [{'name': f'alias{i}'} for i in range(99)]
        aliases = {'/commits/' + t['name']: api['/commits/v2'] for t in tags}
        self.change_api({'/tags': tags, '/tags2': [{'name': 'v1'}], **aliases})
        self.assertIn('BEHIND', self.cli(code=1))

    def test_version_ambiguous(self):
        self.fixture()
        meta = self.meta()
        del meta['ref']
        self.save(meta)
        previous = json.loads((self.home / 'responses').read_text())
        self.git('restore', '--source=v1', '--', 'demo')
        self.publish('v3', 'v1')
        self.change_api({key: value for key, value in previous.items() if key.startswith('/git/')})
        head = self.git('rev-parse', 'v2')
        old, new = self.git('rev-parse', 'v1'), self.git('rev-parse', 'v3')
        self.change_api({'/tags': [{'name': t} for t in ('v2', 'v1', 'v3')],
                         '/commits/v2': previous['/commits/v2'],
                         '/compare/v2...main': {},
                         f'/compare/{old}...{head}': dict(status='ahead'),
                         f'/compare/{new}...{head}': dict(status='behind')})
        self.check_unknown('conflicting')

    def test_version_forward(self):
        self.fixture()
        self.assertIn('BEHIND', self.cli(code=1))
        self.cli('upgrade', '--all-behind')
        self.assertEqual(self.meta()['ref'], 'v2')
        self.assertEqual((self.dest / 'SKILL.md').read_bytes(), (self.src / 'SKILL.md').read_bytes())

    def test_version_identical(self):
        self.fixture()
        (self.repo / 'other').touch()
        self.git('restore', '--source=v1', '--', 'demo')
        self.publish('v3', 'v1')
        before = self.install_state()
        self.assertIn('SAME', self.cli())
        self.cli('upgrade', '--all-behind')
        self.assertEqual(self.install_state(), before)

    def test_version_http(self):
        self.history_case('unreachable')
        result = self.cli('--json', code=2)
        self.assertIn('HTTP 503', result)
        self.assertNotIn('verdict', result)

    def test_root(self):
        self.fixture(root=True)
        self.lifecycle()

    def test_nested(self):
        self.fixture()
        self.lifecycle()

    def lifecycle(self):
        self.assertIn('BEHIND', self.cli(code=1))
        self.cli('upgrade', 'demo')
        self.assertEqual(self.meta()['skillFolderHash'], self.git('rev-parse', self.tree))
        self.assertEqual([p.name for p in self.dest.iterdir()], ['SKILL.md'])
        self.assertIn('SAME', self.cli())
        (self.dest / 'SKILL.md').write_text('local')
        result = self.cli(code=1)
        self.assertIn('FORKED', result)
        self.assertIn('differs SKILL.md', result)
        self.cli('pin', 'demo')
        self.assertIn('PINNED', self.cli())

    def test_branch_pin(self):
        self.fixture()
        (self.repo / 'other').touch()
        self.publish()
        before = self.lock.read_bytes()
        self.cli('pin', 'demo', '--dry-run')
        self.assertEqual(self.lock.read_bytes(), before)
        self.cli('pin', 'demo')
        baseline = self.git('rev-parse', self.tree)
        (self.repo / 'other').write_text('unrelated')
        self.publish()
        self.assertIn('PINNED', self.cli())
        (self.src / 'SKILL.md').write_text(manifest('another release'))
        self.publish()
        self.assertIn('FORKED', self.cli(code=1))
        self.assertEqual(self.meta()['pinTree'], baseline)
        self.assertEqual(self.meta()['pinRef'], 'main')
        self.cli('pin', 'demo')
        self.assertIn('PINNED', self.cli())
        (self.dest / 'extra').touch()
        self.assertIn('changed since install', self.cli(code=1))

    def test_legacy_and_moved_tag(self):
        self.fixture()
        self.save(dict(self.meta(), pinRef='v2'))
        before = self.lock.read_bytes()
        self.assertIn('revalidate', self.cli(code=1))
        self.assertEqual(before, self.lock.read_bytes())
        self.cli('pin', 'demo')
        self.assertIn('PINNED', self.cli())
        (self.src / 'SKILL.md').write_text(manifest('retagged'))
        self.publish('v2', 'v1')
        self.assertIn('FORKED', self.cli(code=1))
        (self.repo / 'extra').touch()
        self.publish('v3', 'v1')
        self.assertIn('upstream moved v2 -> v3', self.cli(code=1))

    def failed_upgrade(self):
        before = self.lock.read_bytes()
        result = self.cli('upgrade', 'demo', '--force', code=1)
        self.assertEqual(self.lock.read_bytes(), before)
        self.assertEqual((self.dest / 'SKILL.md').read_text(), manifest('original'))
        self.assertTrue((self.dest / 'stale').exists())
        return result

    def install_hook(self, source):
        (self.home / 'sitecustomize.py').write_text(source)
        self.env.update(PYTHONPATH=str(self.home), DEST=str(self.dest))

    def test_copy_and_replacement_failures(self):
        self.fixture()
        # Fail a filesystem operation in the CLI subprocess, without touching the real home.
        self.install_hook("""
import os, sys
def fault(event, args):
    if event == 'shutil.copytree' and os.environ['FAIL'] == 'copy' and '.backups' not in str(args[1]):
        raise OSError('simulated copy failure')
    if event == 'os.rename' and os.environ['FAIL'] == 'replace' and str(args[1]) == os.environ['DEST']:
        os.environ['FAIL'] = ''
        raise OSError('simulated replace failure')
sys.addaudithook(fault)
""")
        for op in ('copy', 'replace'):
            self.env['FAIL'] = op
            self.assertIn('simulated ' + op, self.failed_upgrade())

    def test_snapshot_mismatch(self):
        self.fixture()
        (self.src / 'SKILL.md').write_text(manifest('moved after comparison'))
        self.git('commit', '-am', 'move')
        self.git('tag', '-f', 'v2')
        self.assertIn('mismatch', self.failed_upgrade())

    def directory_link(self, link, target):
        if os.name == 'nt':
            subprocess.check_call(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                                  env=self.env, stdout=subprocess.DEVNULL)
        else:
            link.symlink_to(target, target_is_directory=True)

    def test_protected_destinations(self):
        self.fixture()
        moved = self.home / 'external'
        self.dest.rename(moved)
        self.directory_link(self.dest, moved)
        self.assertIn('link', self.failed_upgrade())
        if os.name == 'nt':
            self.dest.rmdir()
        else:
            self.dest.unlink()
        moved.rename(self.dest)
        subprocess.check_call(['git', 'init', '-q', str(self.dest)], env=self.env)
        self.assertIn('Git', self.failed_upgrade())
        self.assertTrue((self.dest / '.git').is_dir())

    def test_force_backup_and_conflict(self):
        self.fixture()
        (self.dest / 'extra').write_text('my changes')
        tool = self.home / '.codex/skills/demo'
        tool.mkdir(parents=True)
        (tool / 'private').touch()
        other = self.home / '.cursor/skills/demo'
        other.parent.mkdir(parents=True)
        self.directory_link(other, self.dest)
        backups = self.home / '.agents/.backups'
        before = self.lock.read_bytes()
        self.cli('upgrade', 'demo', '--force', '--dry-run')
        self.assertFalse(backups.exists())
        self.assertEqual(before, self.lock.read_bytes())
        self.assertIn('real folder', self.cli('upgrade', 'demo', '--force'))
        self.assertTrue((tool / 'private').exists())
        self.assertEqual((other / 'SKILL.md').read_text(), manifest('current'))
        self.assertEqual((next(backups.iterdir()) / 'extra').read_text(), 'my changes')

    def test_escape_and_missing_path(self):
        self.fixture()
        meta = self.meta()
        self.save(dict(meta, skillPath='../demo/SKILL.md'))
        self.assertIn('invalid skill location', self.failed_upgrade())
        del meta['skillPath']
        self.save(meta)
        self.assertIn('BEHIND', self.cli(code=1))

    def test_corrupt_copy_is_rejected_before_replacement(self):
        self.fixture()
        self.install_hook("""
import os, sys
from pathlib import Path
def corrupt(event, args):
    # The Windows fast path may bypass per-file copy and metadata events.
    if event == 'shutil.copystat' and Path(args[1]).name == 'demo':
        (Path(args[1]) / 'SKILL.md').write_text('corrupted in transit')
    if event == 'os.rename' and os.fspath(args[0]) == os.environ['DEST']:
        Path(os.environ['HOME'], 'displaced').touch()
sys.addaudithook(corrupt)
""")
        self.assertIn('tree hash mismatch', self.failed_upgrade())
        self.assertFalse((self.home / 'displaced').exists())

    def test_download_failure(self):
        self.fixture()
        self.save(dict(self.meta(), sourceUrl=(self.home / 'absent').as_uri()))
        self.assertIn('clone failed', self.failed_upgrade())

    def test_outbound_link(self):
        self.fixture()
        if os.name == 'nt' and self.git('config', '--default', 'true', '--get', 'core.symlinks') == 'false':
            self.skipTest('Git checkout materializes file links as text')
        try:
            (self.src / 'outside').symlink_to('../../external')
        except PermissionError:
            self.skipTest('file symlink creation unavailable')
        self.publish('v3', 'v1')
        self.assertIn('unsafe link', self.failed_upgrade())

    def test_linked_shared_directory(self):
        self.fixture()
        shared = self.dest.parent
        external = self.home / 'other-library'
        shared.rename(external)
        self.directory_link(shared, external)
        self.assertIn('link', self.failed_upgrade())

    def batch(self):
        self.fixture()
        self.second = self.dest.parent / 'second'
        self.lock.write_text(json.dumps({'skills': {'demo': self.meta(), 'second': self.meta()}}))
        self.tool = self.home / '.codex/skills'
        self.tool.mkdir(parents=True)
        self.cli('link', 'demo')
        self.before = self.lock.read_bytes()
        self.install_hook("""
import os, sys
from pathlib import Path
def fault(event, args):
    mode = os.getenv('FAULT')
    if event == 'os.rename' and mode:
        target = Path(args[1])
        if target.name == 'second' and mode == 'interrupt':
            os._exit(23)
        if (target.name == 'second' and mode == 'second') or (
                target.name == '.skill-lock.json' and mode == 'lock'):
            os.environ.pop('FAULT')
            raise OSError('simulated ' + mode)
        if mode == 'stage' and Path(args[0]) == Path(os.environ['DEST']):
            Path(os.environ['HOME'], 'displaced').touch()
    if event == 'shutil.copytree' and mode == 'stage' and Path(args[1]).name == 'second':
        raise OSError('simulated stage')
sys.addaudithook(fault)
""")

    def assert_prior_batch(self):
        self.env.pop('FAULT', None)
        self.assertEqual(self.before, self.lock.read_bytes())
        self.assertFalse(self.second.exists())
        self.assertFalse(os.path.lexists(self.tool / 'second'))
        self.assertEqual((self.tool / 'demo/SKILL.md').read_text(), manifest('original'))

    def retry_batch(self):
        self.assert_prior_batch()
        self.cli('upgrade', 'demo', 'second')
        for name in ('demo', 'second'):
            self.assertEqual((self.tool / name / 'SKILL.md').read_text(), manifest('current'))
            self.assertEqual(json.loads(self.lock.read_text())['skills'][name]['ref'], 'v2')

    def test_batch_rollback(self):
        self.batch()
        for mode in ('second', 'lock', 'stage'):
            self.env['FAULT'] = mode
            output = self.cli('upgrade', 'demo', 'second', code=1)
            self.assertIn('simulated ' + mode, output)
            self.assert_prior_batch()
            self.assertNotIn('UPGRADED', output)
            self.assertFalse((self.home / 'displaced').exists())
        self.retry_batch()

    def test_interrupted_batch(self):
        self.batch()
        self.env['FAULT'] = 'interrupt'
        self.cli('upgrade', 'demo', 'second', code=23)
        del self.env['FAULT']
        pending = self.dest.parent / '.upgrade-pending'
        for args in [('pin', 'demo'), ('link', 'second'), ('upgrade', 'demo')]:
            report = self.cli(*args, code=1)
            self.assertIn(str(pending), report)
            self.assertIn('restore', report)
        self.assertEqual(self.before, (pending / 'lock.before').read_bytes())
        self.assertEqual(self.before, self.lock.read_bytes())
        self.dest.rename(self.home / 'quarantined')
        (pending / 'previous/demo').rename(self.dest)
        pending.rename(self.home / 'archive')
        self.retry_batch()

    def test_offline_drift_and_link(self):
        self.fixture()
        tool = self.home / '.codex/skills'
        tool.mkdir(parents=True)
        if os.name == 'nt':
            self.install_hook("""
import sys
def deny(event, args):
    if event == 'os.symlink':
        raise PermissionError('exercise junction fallback')
sys.addaudithook(deny)
""")
        self.cli('link')
        link = tool / 'demo'
        self.assertTrue(link.samefile(self.dest))
        if os.name == 'nt':
            self.assertFalse(link.is_symlink())
        else:
            self.assertFalse(link.readlink().is_absolute())
        self.assertIn('already there 1', self.cli('link'))
        (self.dest / 'extra').touch()
        self.assertIn('DRIFT', self.cli('--offline', code=1))

    def test_interrupt_after_lock_commit(self):
        self.batch()
        self.install_hook("""
import os, sys
from pathlib import Path
replace = os.replace
def interrupt(src, dest, *args, **kwargs):
    replace(src, dest, *args, **kwargs)
    if Path(dest).name == '.skill-lock.json':
        raise KeyboardInterrupt
os.replace = interrupt
""")
        result = subprocess.run([sys.executable, str(SCRIPTS / 'sync.py'), 'upgrade', 'demo', 'second'],
                                env=self.env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.meta()['ref'], 'v2')
        self.assertEqual((self.dest / 'SKILL.md').read_text(), manifest('current'))
        self.assertTrue(self.second.exists())
        self.assertIn('restore', self.cli('link', code=1))

    def test_misdirected_link(self):
        self.fixture()
        tool = self.home / '.codex/skills'
        tool.mkdir(parents=True)
        self.directory_link((tool / 'demo'), self.repo)
        self.assertIn('wrong or broken', self.cli('upgrade', 'demo'))
        self.assertTrue((tool / 'demo').samefile(self.repo))

    def test_failed_rollback_without_previous(self):
        self.batch()
        self.install_hook("""
import sys
from pathlib import Path
def fault(event, args):
    if event == 'os.rename':
        if Path(args[1]).name == '.skill-lock.json':
            raise OSError('lock failed')
        if Path(args[0]).parent.name == 'skills':
            raise OSError('restore failed')
sys.addaudithook(fault)
""")
        self.assertIn('restore failed', self.cli('upgrade', 'second', code=1))
        self.assertIn('restore', self.cli('pin', 'demo', code=1))
        self.assertEqual(self.before, self.lock.read_bytes())
        self.assertTrue((self.dest.parent / '.upgrade-pending/plan.json').exists())

    def check_retirement(self, root, broken=False):
        self.fixture(root)
        before = self.lock.read_bytes()
        if broken:
            (self.src / 'SKILL.md').write_text('oops')
        else:
            (self.src / 'SKILL.md').unlink()
        (self.src / 'README.md').touch()
        self.publish('v3', 'v1')
        verdict = 'invalid' if broken else 'gone'
        self.assertIn(verdict, self.cli(code=1).lower())
        for args in [('pin', 'demo'), ('upgrade', 'demo', '--force'),
                     ('upgrade', 'demo', '--dry-run')]:
            self.assertIn(verdict, self.cli(*args, code=1).lower())
        self.assertIn(verdict, self.cli('upgrade', '--all-behind').lower())
        self.assertEqual(before, self.lock.read_bytes())
        self.assertEqual((self.dest / 'SKILL.md').read_text(), manifest('original'))

    def test_retired_root(self):
        self.check_retirement(True)

    def test_retired_nested(self):
        self.check_retirement(False)

    def test_retired_invalid(self):
        self.check_retirement(False, True)

    def test_global_ignored(self):
        self.fixture()
        (self.home / '.gitconfig').write_text('[core]\n  excludesFile = ~/.ignored\n')
        (self.home / '.ignored').write_text('notes.local\n')
        notes = self.dest / 'notes.local'
        contents = b'private-notes\x00'
        notes.write_bytes(contents)
        self.assertIn('ignored', self.cli('upgrade', '--all-behind').lower())
        self.assertEqual(notes.read_bytes(), contents)
        self.assertIn('ignored', self.cli('upgrade', 'demo', '--dry-run', code=1).lower())
        self.assertIn('DRIFT', self.cli('--offline', code=1))
        self.cli('upgrade', 'demo', '--force')
        saved = next((self.home / '.agents/.backups').iterdir())
        shutil.copytree(saved, self.home / 'restore')
        self.assertEqual((self.home / 'restore/notes.local').read_bytes(), contents)

    def test_repository_ignored(self):
        self.fixture()
        (self.src / '.gitignore').write_text('cache/\n')
        self.publish('v3', 'v1')
        self.cli('upgrade', 'demo')
        (self.dest / 'cache').mkdir()
        (self.dest / 'cache/user.txt').write_text('my data')
        self.assertIn('ignored', self.cli(code=1).lower())
        self.assertIn('ignored', self.cli('upgrade', 'demo', code=1).lower())

    def test_corrupt_backup(self):
        self.fixture()
        self.install_hook("""
import sys
from pathlib import Path
def corrupt(event, args):
    if event == 'shutil.copystat' and '.backups' in Path(args[1]).parts and Path(args[1]).is_dir():
        (Path(args[1]) / 'SKILL.md').write_text('lost')
sys.addaudithook(corrupt)
""")
        self.assertIn('backup', self.failed_upgrade())

    def test_bad_lock(self):
        self.fixture()
        for data in ('{', '{"skills":[]}', '{"skills":{"demo":false}}',
                     '{"skills":{"demo":{"source":12}}}', '{"skills":{"demo":{"skillPath":{}}}}'):
            with self.subTest(data=data):
                self.lock.write_text(data)
                for args in [(), ('--offline',), ('pin', 'demo'), ('upgrade', 'demo')]:
                    report = self.cli(*args, code=1)
                    self.assertIn('lock', report.lower())
                    self.assertNotIn('Traceback', report)
                    self.assertNotIn('LOCAL', report)
                    self.assertEqual(data, self.lock.read_text())
        self.save({})
        self.assertIn('LOCAL', self.cli())

    def stage_conflict(self, mode):
        self.batch()
        self.env['CHANGE'] = mode
        self.install_hook("""
from pathlib import Path
import os, sys
home = Path.home()
demo = Path(os.environ['DEST'])
def edit(event, args):
    if event == 'os.rename' and Path(args[0]) == demo:
        (home / 'displaced').touch()
    if event != 'shutil.copytree' or not os.getenv('CHANGE'):
        return
    mode = os.environ.pop('CHANGE')
    if mode == 'edit':
        (demo / 'SKILL.md').write_text('edited')
    if mode == 'add':
        (demo / 'notes').write_text('notes')
    if mode == 'delete':
        (demo / 'stale').unlink()
    if mode == 'create':
        (demo.parent / 'second').mkdir()
        (demo.parent / 'second/notes').touch()
    if mode == 'lock':
        with (home / '.agents/.skill-lock.json').open('ab') as f:
            f.write(b' ')
sys.addaudithook(edit)
""")
        result = subprocess.run([sys.executable, str(SCRIPTS / 'sync.py'), 'upgrade',
                                 'demo', 'second', '--force'], env=self.env, text=True, capture_output=True)
        report = result.stdout + result.stderr
        self.assertFalse((self.home / 'displaced').exists(), report)
        self.assertEqual(result.returncode, 1, report)
        self.assertIn('changed', report)
        self.assertNotIn('UPGRADED', report)
        self.assertEqual(self.lock.read_bytes(), self.before + (b' ' if mode == 'lock' else b''))
        self.assertEqual((self.dest / 'notes').exists(), mode == 'add')
        self.assertEqual((self.dest / 'stale').exists(), mode != 'delete')
        self.assertEqual((self.second / 'notes').exists(), mode == 'create')
        self.assertEqual((self.dest / 'SKILL.md').read_text(),
                         'edited' if mode == 'edit' else manifest('original'))
        del self.env['CHANGE']
        self.cli('upgrade', 'demo', 'second', '--force')

    def test_staging_edit(self):
        self.stage_conflict('edit')

    def test_staging_add(self):
        self.stage_conflict('add')

    def test_staging_delete(self):
        self.stage_conflict('delete')

    def test_staging_create(self):
        self.stage_conflict('create')

    def test_staging_lock(self):
        self.stage_conflict('lock')

    def late_change(self, mode):
        self.batch()
        self.env['LATE'] = mode
        self.install_hook("""
import os
from pathlib import Path
demo = Path(os.environ['DEST'])
# Older pathlib caches os.rename at import time. Wrap the actual swap instead.
rename = Path.rename
def late(src, dst):
    result = rename(src, dst)
    if Path(dst) != demo or not os.getenv('LATE'):
        return result
    change = os.environ.pop('LATE')
    if change == 'first':
        (demo / 'edited').write_text('keep')
    elif change == 'lock':
        with (demo.parent.parent / '.skill-lock.json').open('ab') as stream:
            stream.write(b' ')
    else:
        second = demo.parent / 'second'
        second.mkdir()
        (second / 'edited').write_text('keep')
    return result
Path.rename = late
""")
        output = self.cli('upgrade', 'demo', 'second', '--force', code=1)
        self.assertNotIn('UPGRADED', output)
        self.assertEqual(self.before + (b' ' if mode == 'lock' else b''), self.lock.read_bytes())
        self.assertFalse(os.path.lexists(self.tool / 'second'))
        self.assertTrue((self.tool / 'demo').samefile(self.dest))
        self.assertTrue(any((self.home / '.agents/.backups').iterdir()))
        pending = self.dest.parent / '.upgrade-pending'
        del self.env['LATE']
        if mode == 'first':
            self.assertEqual((self.dest / 'edited').read_text(), 'keep')
            self.assertEqual((pending / 'previous/demo/SKILL.md').read_text(), manifest('original'))
            self.assertIn('restore', self.cli('link', code=1))
            self.dest.rename(self.home / 'edited-copy')
            (pending / 'previous/demo').rename(self.dest)
            pending.rename(self.home / 'recovery')
        else:
            self.assertEqual((self.dest / 'SKILL.md').read_text(), manifest('original'))
            self.assertFalse(pending.exists())
            if mode == 'second':
                self.assertEqual((self.second / 'edited').read_text(), 'keep')
                self.second.rename(self.home / 'edited-copy')
        self.cli('upgrade', 'demo', 'second')
        self.assertTrue((self.tool / 'second').samefile(self.second))

    def test_late_new_destination(self):
        self.late_change('second')

    def test_late_modified_replacement(self):
        self.late_change('first')

    def test_late_lock(self):
        self.late_change('lock')

    def test_upgrade_empty_tools(self):
        self.fixture()
        auto = self.home / '.codex/skills'
        auto.mkdir(parents=True)
        (self.home / '.agents/skills-sync.json').write_text('{"tools":{}}')
        self.cli('upgrade', 'demo')
        self.assertFalse(os.path.lexists(auto / 'demo'))
        explicit = self.home / 'explicit'
        self.cli('upgrade', 'demo', '--force', '--tool', f'only={explicit}')
        self.assertTrue((explicit / 'demo').samefile(self.dest))
        self.assertFalse(os.path.lexists(auto / 'demo'))

    def test_staged_first_copy_changed(self):
        self.batch()
        self.install_hook("""
import sys
from pathlib import Path
def edit(event, args):
    if event == 'shutil.copytree' and Path(args[1]).name == 'second':
        (Path(args[1]).parent / 'demo/SKILL.md').write_text('damaged')
    if event == 'os.rename' and Path(args[0]).parent.name == 'skills':
        (Path.home() / 'displaced').touch()
sys.addaudithook(edit)
""")
        self.assertIn('staged', self.cli('upgrade', 'demo', 'second', code=1))
        self.assertFalse((self.home / 'displaced').exists())
        self.assert_prior_batch()

    def test_invalid_source_before_network(self):
        self.fixture()
        self.save(dict(self.meta(), source='owner/ '))
        (self.home / 'api.py').write_text("from pathlib import Path; (Path.home()/'called').touch()")
        self.assertIn('lock', self.cli(code=1))
        self.assertFalse((self.home / 'called').exists())

    def test_retired_invalid_root(self):
        self.check_retirement(True, True)

    def test_missing_original_during_rollback(self):
        self.batch()
        self.install_hook("""
import os, sys
from pathlib import Path
def fault(event, args):
    if event == 'os.rename' and Path(args[1]).name == 'second':
        (Path(args[0]).parents[1] / 'previous/demo').rename(Path.home() / 'moved-original')
        raise OSError('conflict')
sys.addaudithook(fault)
""")
        self.cli('upgrade', 'demo', 'second', code=1)
        self.assertTrue(self.dest.exists())
        self.assertIn('restore', self.cli('link', code=1))
        self.assertEqual(self.lock.read_bytes(), self.before)

    def test_no_partial_reports(self):
        self.history_case('unreachable')
        self.lock.write_text(json.dumps({'skills': {'absent': {}, 'demo': self.meta()}}))
        result = self.cli('upgrade', '--all-behind', code=2)
        self.assertNotIn('SKIP', result)

    def test_edit_during_auto_selection(self):
        self.fixture()
        api = self.home / 'api.py'
        api.write_text(api.read_text() + """
if path.startswith('/compare/') and 'main' not in path:
    (Path.home()/'.agents/skills/demo/SKILL.md').write_text('edited during comparison')
""")
        before = self.lock.read_bytes()
        self.cli('upgrade', '--force', '--all-behind', code=1)
        self.assertEqual((self.dest / 'SKILL.md').read_text(), 'edited during comparison')
        self.assertEqual(self.lock.read_bytes(), before)
