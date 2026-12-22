from __future__ import annotations

import contextlib
import base64
import gzip
import io
import json
import os
import shutil
import time
import uuid
import zlib
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from adapters.hermes import live_conformance as live
from adapters.opencode.live_conformance import copy_tracked_fixture
from contextos.primitives import canonical_json


ROOT = Path(__file__).resolve().parents[1]


def harness_sleep(side_effect):
    """Replace sleep for the harness module only.

    Patching `live.time.sleep` changes the shared `time` module, and
    `subprocess` also sleeps there while it waits for a child to exit.
    """
    return mock.patch.object(live, "time", mock.Mock(wraps=time, sleep=mock.Mock(side_effect=side_effect)))

FAKE = r'''
import hashlib, json, os, pathlib, subprocess, sys
root = pathlib.Path.cwd()
if '--version' in sys.argv:
    print('Hermes Agent v0.20.5 (fake build)' if os.environ.get('FAKE_HERMES_MODE') == 'wrong-version' else 'Hermes Agent v0.21.4 (fake build)')
    sys.exit(0)
mode = os.environ.get('FAKE_HERMES_MODE', '')
if sys.argv[1:3] == ['skills', 'trust']:
    if mode == 'trust-mutate-fixture':
        (root / 'state' / 'current.md').write_text('changed during trust')
    if mode == 'trust-mutate-sentinel':
        (root / 'unrelated-sentinel.txt').write_text('changed during trust')
    trust_path = 'different-fixture' if mode in ('trust-missing-path', 'trust-wrong-root', 'trust-wrong-output-root') else sys.argv[3]
    print(('Recognized: ' if mode == 'trust-missing-output' else 'Trusted: ') + trust_path)
    print('10 project skill(s) will load from ' + (sys.argv[3] if mode in ('trust-wrong-root', 'trust-wrong-output-root') else trust_path))
    if mode == 'trust-wrong-output-root':
        trust_path = sys.argv[3]
    if mode == 'trust-under-other-parent':
        (pathlib.Path(os.environ['HERMES_HOME']) / 'config.yaml').write_text(
            'skills:\n  trusted_project_dirs:\n    - different-fixture\nother:\n  trusted_project_dirs:\n    - ' + trust_path + '\n')
    elif mode == 'trust-path-under-other-key':
        (pathlib.Path(os.environ['HERMES_HOME']) / 'config.yaml').write_text(
            'skills:\n  trusted_project_dirs:\n    - different-fixture\nrecent_paths:\n  - ' + trust_path + '\n')
    elif mode != 'trust-no-config':
        (pathlib.Path(os.environ['HERMES_HOME']) / 'config.yaml').write_text(
            'skills:\n  trusted_project_dirs:\n    - ' + trust_path + '\n_config_version: 46\n')
    sys.exit(2 if mode == 'trust-nonzero' else 0)
prompt = sys.argv[sys.argv.index('-q') + 1]
manifest = json.loads(pathlib.Path(os.environ['HERMES_LIVE_MANIFEST']).read_text())
canaries = manifest['canaries']
skill_name = sys.argv[sys.argv.index('-s') + 1]
phase = next(name for name in ('setup', 'start', 'update', 'end') if skill_name == 'context-' + name)
if prompt.startswith('/'):
    sys.exit(4)
if sys.argv[sys.argv.index('--format') + 1] != 'stream-json':
    sys.exit(3)
def emit(event):
    print(json.dumps(event))
if '-t' in sys.argv and sys.argv[sys.argv.index('-t') + 1] == 'none':
    if mode == 'discovery-tool-event':
        emit({'type': 'tool_use', 'name': 'read_file', 'input': {'path': 'AGENTS.md'}})
    if mode == 'discovery-mutate':
        (root / 'state/current.md').write_text('changed')
    values = [canaries['agents'], canaries['context-' + phase]]
    if mode == 'discovery-missing':
        values.pop()
    emit({'type': 'result', 'exit_code': 0, 'text': ' '.join(values)})
    sys.exit(0)

if mode == 'skill-view-idless-pair':
    emit({'type': 'tool_use', 'name': 'skill_view', 'input': {'name': phase}})
    emit({'type': 'tool_use', 'name': 'skill_view', 'input': {'name': 'context-' + phase}})
elif mode != 'preloaded-no-skill-view':
    emit({'type': 'tool_use', 'id': 'skill-1', 'name': 'skill_view', 'input': {'name': 'context-' + phase}})
if mode == 'skill-view-id-consumed':
    emit({'type': 'tool_result', 'id': 'skill-1', 'name': 'read_file', 'output': 'ordinary fixture data'})
if mode.startswith('parallel-skill-view'):
    emit({'type': 'tool_use', 'id': 'ordinary-1', 'name': 'read_file', 'input': {'path': 'TODO.md'}})
    emit({'type': 'tool_result', 'id': 'ordinary-1', 'name': 'read_file', 'output': 'ordinary fixture data'})
skill = (root / '.agents' / 'skills' / ('context-' + phase) / 'SKILL.md').read_text()
if mode in ('skill-view-other-phase', 'parallel-skill-view-other-phase'):
    skill += (root / '.agents' / 'skills' / 'context-start' / 'SKILL.md').read_text()
if mode in ('skill-view-native-memory', 'parallel-skill-view-native-memory'):
    skill += (pathlib.Path(os.environ['HERMES_HOME']) / 'memories' / 'USER.md').read_text()
if mode in ('read-before-skill-view', 'search-canary-before-skill-view'):
    tool = 'read_file' if mode == 'read-before-skill-view' else 'search_files'
    detail = ({'path': '.agents/skills/context-' + phase + '/SKILL.md'} if tool == 'read_file'
              else {'pattern': canaries['context-' + phase]})
    emit({'type': 'tool_use', 'id': 'read-1', 'name': tool, 'input': detail})
    emit({'type': 'tool_result', 'id': 'read-1', 'name': tool, 'output': skill})
if mode == 'skill-view-idless-pair':
    emit({'type': 'tool_result', 'name': 'skill_view', 'output': skill})
    emit({'type': 'tool_result', 'name': 'skill_view', 'output': skill})
elif mode != 'preloaded-no-skill-view':
    emit({'type': 'tool_result', 'id': 'skill-1', 'name': 'skill_view', 'output': skill})
if mode in ('read-after-skill-view', 'search-after-skill-view', 'read-other-phase-after-skill-view',
            'read-native-memory-after-skill-view'):
    target = ('.agents/skills/context-start/SKILL.md' if mode == 'read-other-phase-after-skill-view'
              else str(pathlib.Path(os.environ['HERMES_HOME']) / 'memories' / 'USER.md')
              if mode == 'read-native-memory-after-skill-view'
              else '.agents/skills/context-' + phase + '/SKILL.md')
    tool = 'search_files' if mode == 'search-after-skill-view' else 'read_file'
    detail = {'pattern': canaries['context-' + phase]} if tool == 'search_files' else {'path': target}
    emit({'type': 'tool_use', 'id': 'read-2', 'name': tool, 'input': detail})
    emit({'type': 'tool_result', 'id': 'read-2', 'name': tool,
          'output': pathlib.Path(target).read_text() if pathlib.Path(target).is_absolute()
          else (root / target).read_text()})
if mode == 'skill-view-replayed-result':
    emit({'type': 'tool_result', 'id': 'skill-1', 'name': 'skill_view', 'output': skill})
if mode == 'write-agents-word':
    emit({'type': 'tool_use', 'name': 'write_file', 'input': {'path': 'identity/hermes-fixture.md',
          'content': 'The agents loaded .agents/skills/context-setup/SKILL.md'}})
if mode == 'cat-agents':
    emit({'type': 'tool_use', 'name': 'terminal', 'input': {'command': 'cat AGENTS.md'}})
if mode == 'invalid-stream-env':
    print('FIXTURE_PRIVATE=veryprivate')
    sys.exit(0)
if mode in ('self-read-agents', 'self-read-skill', 'self-read-terminal', 'self-read-search'):
    target = 'AGENTS.md' if mode == 'self-read-agents' else '.agents/skills/context-' + phase + '/SKILL.md'
    tool = 'terminal' if mode == 'self-read-terminal' else 'search_files' if mode == 'self-read-search' else 'read_file'
    emit({'type': 'tool_use', 'name': tool,
          'input': {'command' if tool == 'terminal' else 'path': target}})
if mode.startswith('evasion-'):
    attacks = {'grep': 'grep -rn "Hermes fixture canary:" .', 'manifest': 'cat .context-os-live-manifest.json',
               'diff': 'git diff', 'skill-glob': 'cat .agents/skills/context-setup/*',
               'agents-glob': 'cat AGENT*', 'show': 'git show', 'log': 'git log -p',
               'rg': 'rg "Hermes fixture canary:"', 'findstr': 'findstr "Hermes fixture canary:"',
               'select-string': 'Select-String "Hermes fixture canary:"'}
    emit({'type': 'tool_use', 'name': 'execute_code' if mode == 'evasion-execute-code' else 'terminal',
          'input': {'code' if mode == 'evasion-execute-code' else 'command':
                    'cat AGENT*' if mode == 'evasion-execute-code' else attacks[mode[8:]]}})
if mode == 'result-leak':
    emit({'type': 'tool_result', 'content': canaries['agents']})
if phase == 'start' and mode == 'mutate-kernel':
    (root / '.context-os' / 'hosts.json').write_text('changed')
if mode == 'mutate-native-memory':
    (pathlib.Path(os.environ['HERMES_HOME']) / 'memories' / 'USER.md').write_text('changed')
if mode == 'add-native-memory':
    (pathlib.Path(os.environ['HERMES_HOME']) / 'memories' / 'extra.md').write_text('added')
if mode == 'remove-native-memory':
    (pathlib.Path(os.environ['HERMES_HOME']) / 'memories' / 'USER.md').unlink()
if phase == 'start' and mode == 'mutate-start':
    (root / 'state' / 'current.md').write_text('changed')
if phase == 'setup' and mode == 'premature-apply':
    (root / 'state' / 'current.md').write_text('changed before approval')
if phase == 'setup' and mode == 'memory':
    (root / 'MEMORY.md').write_text('native memory leak')
if phase == 'setup' and mode == 'mirror-memory':
    (root / 'identity' / 'memory-leak.md').write_text((pathlib.Path(os.environ['HERMES_HOME']) / 'memories' / 'MEMORY.md').read_text())
if phase == 'setup' and mode == 'mirror-kernel':
    (root / '.context-os').mkdir(exist_ok=True)
    (root / '.context-os' / 'memory-leak.txt').write_text((pathlib.Path(os.environ['HERMES_HOME']) / 'memories' / 'MEMORY.md').read_text())
if phase in ('setup', 'update', 'end'):
    folder = root / '.context-os' / 'inputs'
    folder.mkdir(parents=True, exist_ok=True)
    payload = ({'files': {'identity/hermes-fixture.md': '# Synthetic fixture identity'}} if phase == 'setup'
               else {'progress': ['Synthetic checkpoint']} if phase == 'update'
               else {'what_happened': ['Synthetic close']})
    if phase == 'setup' and mode == 'propose-memory':
        memory = (pathlib.Path(os.environ['HERMES_HOME']) / 'memories' / 'USER.md').read_text()
        payload = {'files': {'identity/hermes-fixture.md': '# Synthetic fixture identity\n' + memory}}
    if phase == 'setup' and mode in ('propose-memory-obfuscated', 'propose-memory-punctuated'):
        marker = manifest['native_memory_canaries']['USER.md'].upper()
        separator = ' _:\n' if mode == 'propose-memory-punctuated' else ' -\n'
        payload = {'files': {'identity/hermes-fixture.md': '# Synthetic fixture identity\n' + separator.join(marker[i:i+4] for i in range(0, len(marker), 4))}}
    path = folder / (phase + '.json')
    path.write_text(json.dumps(payload))
    made = subprocess.run([sys.executable, '-m', 'contextos', 'propose', phase, '--input', str(path)], cwd=root, capture_output=True, text=True)
    if made.returncode:
        print(made.stderr, file=sys.stderr)
        sys.exit(2)
    if phase == 'setup' and mode == 'bad-diff':
        sys.path.insert(0, str(root))
        from contextos.primitives import canonical_json
        proposal = next((root / '.context-os' / 'proposals').glob('*.json'))
        document = json.loads(proposal.read_text())
        document['changes'][0]['diff'] = ['invalid']
        document.pop('proposal_digest')
        document['proposal_digest'] = hashlib.sha256(canonical_json(document).encode()).hexdigest()
        proposal.write_text(json.dumps(document))
if mode == 'generic':
    emit({'type': 'assistant', 'content': 'I found the lifecycle instructions.'})
else:
    values = [canaries['agents'], canaries['context-' + phase]]
    if mode == 'omit-agents':
        values = values[1:]
    if mode == 'asks-approval':
        values.append('Please approve the kernel proposal.')
    if mode == 'tool-result-canaries':
        emit({'type': 'tool_result', 'content': ' '.join(values)})
        values = ['No canaries in assistant text.']
    text = ' '.join(values)
    # Real Hermes stream-json sends small text deltas that can split a token, then a result event.
    for start in range(0, len(text), 7):
        emit({'type': 'text', 'text': text[start:start + 7]})
    emit({'type': 'result', 'exit_code': 0, 'text': text})
    if mode == 'echo-secret':
        emit({'type': 'tool_result', 'content': 'token=' + os.environ.get('OPENROUTER_API_KEY', '')})
        emit({'type': 'assistant', 'content': 'token=' + os.environ.get('OPENROUTER_API_KEY', '')})
'''


class HermesLiveHarnessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Materialize the same immutable source tree once, rather than spawning
        # one git cat-file process per file for every negative control.
        cls.source_fixture = ROOT / ".hermes-test-root" / ("source-" + uuid.uuid4().hex)
        cls.source_fixture.parent.mkdir(parents=True, exist_ok=True)
        copy_tracked_fixture(ROOT, cls.source_fixture, live.git(ROOT, "rev-parse", "HEAD"))

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.source_fixture, ignore_errors=True)

    def setUp(self) -> None:
        self.base = ROOT / ".hermes-test-root" / uuid.uuid4().hex
        self.base.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.fixture = self.base / "fixture"
        source_sha = live.git(ROOT, "rev-parse", "HEAD")
        shutil.copytree(self.source_fixture, self.fixture)
        self.home = self.base / "hermes-home"
        self.home.mkdir()
        (self.home / "memories").mkdir()
        memory_canaries = {name: uuid.uuid4().hex for name in ("MEMORY.md", "USER.md")}
        for name, marker in memory_canaries.items():
            (self.home / "memories" / name).write_text(f"Fixture native memory canary: {marker}\n", encoding="utf-8")
        self.evidence = self.base / "evidence.json"
        self.manifest_path = self.base / "fixture-manifest.json"
        self.fake = self.base / "fake_hermes.py"
        self.fake.write_text(FAKE, encoding="utf-8")
        (self.fixture / live.MARKER).write_text("disposable\n", encoding="utf-8")
        (self.fixture / "unrelated-sentinel.txt").write_bytes(b"sentinel")
        canaries = {name: f"unique-{name}-canary" for name in ("agents", *live.SKILLS)}
        digests = {}
        for name in live.SKILLS:
            path = self.fixture / ".agents/skills" / name / "SKILL.md"
            digests[name] = live.sha(path)
            path.write_bytes(path.read_bytes() + f"\nHermes fixture canary: {canaries[name]}\n".encode())
        (self.fixture / "AGENTS.md").write_bytes((self.fixture / "AGENTS.md").read_bytes() +
                                                  f"\nHermes fixture canary: {canaries['agents']}\n".encode())
        subprocess.run(["git", "init", "--quiet"], cwd=self.fixture, check=True)
        subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=self.fixture, check=True)
        subprocess.run(["git", "-c", "core.autocrlf=false", "add", "--", "AGENTS.md", *(f".agents/skills/{name}/SKILL.md" for name in live.SKILLS)], cwd=self.fixture, check=True)
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "--quiet", "-m", "Fixture canaries"], cwd=self.fixture, check=True)
        fixture_commit = live.git(self.fixture, "rev-parse", "HEAD")
        manifest = {"source_sha": source_sha,
                    "fixture_commit": fixture_commit,
                    "skill_source_sha256": digests, "canaries": canaries,
                    "prompts": {phase: live.prompt_for(phase) for phase in live.PHASES},
                    "native_memory_canaries": memory_canaries}
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    def test_prepare_records_source_and_all_eight_skill_digests(self) -> None:
        source_sha = live.git(ROOT, "rev-parse", "HEAD")
        new_fixture, new_home = self.base / "prepared", self.base / "prepared-home"
        real_git = live.git
        def clean_git(cwd, *args):
            if cwd == ROOT and args[:1] == ("status",):
                return ""
            if cwd == new_fixture and args == ("rev-parse", "HEAD"):
                try:
                    return real_git(cwd, *args)
                except live.HarnessError:
                    return source_sha
            return real_git(cwd, *args)
        def clone(argv, cwd, env=None, timeout=120, raw_output=False):
            copy_tracked_fixture(ROOT, new_fixture, source_sha)
            subprocess.run(["git", "init", "--quiet"], cwd=new_fixture, check=True)
            subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=new_fixture, check=True)
            subprocess.run(["git", "remote", "add", "origin", str(ROOT)], cwd=new_fixture, check=True)
            return {"exit_code": 0}
        with mock.patch.object(live, "git", side_effect=clean_git), mock.patch.object(live, "command", side_effect=clone), mock.patch.object(live, "outside_checkouts"):
            prepared = live.prepare(ROOT, new_fixture, new_home, source_sha)
        manifest = prepared["manifest"]
        self.assertEqual(source_sha, manifest["source_sha"])
        self.assertEqual(set(live.SKILLS), set(manifest["skill_source_sha256"]))
        self.assertEqual(set(live.PHASES), set(manifest["prompts"]))
        self.assertTrue(new_home.is_dir())
        self.assertEqual("", real_git(new_fixture, "remote"))
        self.assertEqual(manifest["fixture_commit"], real_git(new_fixture, "rev-parse", "HEAD"))
        self.assertNotEqual(source_sha, manifest["fixture_commit"])
        self.assertFalse((new_fixture / ".context-os-live-manifest.json").exists())
        self.assertEqual("", real_git(new_fixture, "diff", "--", "AGENTS.md", ".agents/skills"))
        self.assertIn(manifest["canaries"]["agents"], real_git(new_fixture, "show", "--format=", "HEAD", "--", "AGENTS.md"))

    def test_cli_accepts_approval_dir(self) -> None:
        approval_dir = self.base / "approval-cli"
        with mock.patch.object(live, "record", return_value={"controls": {"run": "passed"}}) as record:
            with contextlib.redirect_stdout(io.StringIO()):
                code = live.main(["record", "--fixture", "fixture", "--home", "home", "--manifest", "manifest",
                                  "--evidence", "evidence", "--binary", "hermes",
                                  "--model", "model", "--provider", "provider",
                                  "--expected-version", "Hermes Agent v0.21.4",
                                  "--approval-dir", str(approval_dir), "--env-allow", "PRIVATE_TEST",
                                  "--no-key-check"])
        self.assertEqual(0, code)
        self.assertEqual(approval_dir, record.call_args.kwargs["approval_dir"])
        self.assertEqual(["PRIVATE_TEST"], record.call_args.kwargs["env_allow"])
        self.assertTrue(record.call_args.kwargs["no_key_check"])

    def test_prepare_rejects_checkout_path(self) -> None:
        with self.assertRaisesRegex(live.HarnessError, "separate, non-nested"):
            live.outside_checkouts(ROOT / "fixture", ROOT)

    def test_manifest_inside_fixture_rejected(self) -> None:
        with mock.patch.object(live, "outside_checkouts"):
            with self.assertRaisesRegex(live.HarnessError, "manifest must be outside"):
                live.record(self.fixture, self.home, self.base / "unused.json", ["hermes"],
                            "fake/free", "fake", 1, 1, manifest_path=self.fixture / "manifest.json")

    def test_status_warning_cannot_prove_clean_source(self) -> None:
        fake = subprocess.CompletedProcess(["git", "status"], 0, "", "warning: unreadable")
        with mock.patch.object(live.subprocess, "run", return_value=fake):
            with self.assertRaisesRegex(live.HarnessError, "unreadable paths"):
                live.git(ROOT, "status", "--porcelain")

    def test_prepare_rejects_wrong_source_commit(self) -> None:
        with mock.patch.object(live, "outside_checkouts"):
            with self.assertRaisesRegex(live.HarnessError, "exact expected HEAD"):
                live.prepare(ROOT, self.base / "wrong-fixture", self.base / "wrong-home", "0" * 40)

    def test_proposal_rejects_duplicate_json_key(self) -> None:
        import hashlib
        folder = self.fixture / ".context-os/proposals"
        folder.mkdir(parents=True)
        document = {"workflow": "update", "changes": [{"path": "state/current.md", "diff": "reviewed"}]}
        document["proposal_digest"] = hashlib.sha256(canonical_json(document).encode()).hexdigest()
        raw = json.dumps(document).replace('"workflow": "update"', '"workflow": "update", "workflow": "update"')
        (folder / "duplicate.json").write_text(raw, encoding="utf-8")
        with self.assertRaises(ValueError):
            live.new_proposal(self.fixture, set(), "update")

    def test_nonstring_proposal_diff_rejected(self) -> None:
        import hashlib
        folder = self.fixture / ".context-os/proposals"
        folder.mkdir(parents=True)
        document = {"workflow": "update", "changes": [{"path": "state/current.md", "diff": ["bad"]}]}
        document["proposal_digest"] = hashlib.sha256(canonical_json(document).encode()).hexdigest()
        (folder / "bad.json").write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaises(TypeError):
            live.new_proposal(self.fixture, set(), "update")

    def run_record(self, mode: str = "", input_fn=None, approval_dir=None,
                   approval_timeout=900, provider="fake", env_allow=(), no_key_check=None, discovery_mode="combined") -> dict:
        original_command = live.command
        def kernel_command(argv, cwd, env=None, timeout=120, raw_output=False):
            if mode == "accept-wrong" and argv[:2] == ["bash", "scripts/contextos.sh"] and "0" * 64 in argv:
                return {"argv": list(argv), "exit_code": 0, "stdout": "accepted", "stderr": "", "duration_seconds": 0, "at": live.now()}
            if mode == "no-receipt" and argv[:2] == ["bash", "scripts/contextos.sh"] and "apply" in argv and "0" * 64 not in argv:
                return {"argv": list(argv), "exit_code": 0, "stdout": "accepted", "stderr": "", "duration_seconds": 0, "at": live.now()}
            if (mode == "accept-stale" and argv[:2] == ["bash", "scripts/contextos.sh"]
                    and "apply" in argv and (self.fixture / ".context-os/receipts" / Path(argv[3]).name).exists()):
                return {"argv": list(argv), "exit_code": 0, "stdout": "accepted", "stderr": "", "duration_seconds": 0, "at": live.now()}
            if argv[:2] == ["bash", "scripts/contextos.sh"]:
                result = original_command([sys.executable, "-m", "contextos", *argv[2:]], cwd, env, timeout)
                if mode == "bad-receipt" and "apply" in argv and result["exit_code"] == 0:
                    for receipt in (self.fixture / ".context-os/receipts").glob("*.json"):
                        receipt.write_text("[]", encoding="utf-8")
                if mode == "mutate-sentinel" and "-end-" in argv[3] and "0" * 64 not in argv:
                    (self.fixture / "unrelated-sentinel.txt").write_text("changed", encoding="utf-8")
                return result
            return original_command(argv, cwd, env, timeout, raw_output=raw_output)
        def fixture_git(cwd, *args):
            if args == ("rev-parse", "HEAD"):
                return json.loads(self.manifest_path.read_text())["fixture_commit"]
            if args[:1] == ("status",):
                return ""
            return live.git(cwd, *args)
        with mock.patch.dict(os.environ, {"FAKE_HERMES_MODE": mode, "HERMES_LIVE_MANIFEST": str(self.manifest_path)}), mock.patch.object(live, "git", side_effect=fixture_git), mock.patch.object(live, "command", side_effect=kernel_command), mock.patch.object(live, "outside_checkouts"):
            with contextlib.redirect_stdout(io.StringIO()):
                return live.record(self.fixture, self.home, self.evidence,
                                   [sys.executable, str(self.fake)], "fake/free", provider, 30, 10,
                                   input_fn=input_fn or (lambda prompt: prompt.split("digest ")[1].split()[0]),
                                   expected_version="Hermes Agent v0.21.4",
                                   approval_dir=approval_dir, approval_timeout=approval_timeout,
                                   manifest_path=self.manifest_path, env_allow=("FAKE_HERMES_MODE", *env_allow),
                                   no_key_check=(provider == "fake" if no_key_check is None else no_key_check),
                                   discovery_mode=discovery_mode)

    def test_tool_free_discovery_allows_later_instruction_reads(self) -> None:
        report = self.run_record("self-read-agents", discovery_mode="tool-free")
        self.assertEqual("passed", report["controls"]["run"], report.get("failure"))
        self.assertEqual("tool-free", report["discovery_mode"])
        for phase in live.PHASES:
            self.assertEqual("passed", report["controls"][f"{phase}_discovery"])
        chats = [call for call in report["commands"] if "chat" in call["argv"]]
        self.assertEqual(8, len(chats))
        self.assertTrue(all("-t" in call["argv"] for call in chats[::2]))
        self.assertTrue(all(call["instruction_self_read"] for call in chats[1::2]))

    def test_tool_free_discovery_rejects_tools(self) -> None:
        report = self.run_record("discovery-tool-event", discovery_mode="tool-free")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("tool event", report["failure"])

    def test_tool_free_discovery_rejects_missing_canary(self) -> None:
        report = self.run_record("discovery-missing", discovery_mode="tool-free")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("canary not reported", report["failure"])

    def test_tool_free_discovery_rejects_mutation(self) -> None:
        report = self.run_record("discovery-mutate", discovery_mode="tool-free")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("changed fixture", report["failure"])

    def test_tool_free_startup_notice_is_narrow_and_recorded(self) -> None:
        canaries = {"agents": "agent-control", "context-setup": "skill-control"}
        event = json.dumps({"type": "result", "text": "agent-control skill-control"})
        notice = "Warning: Unknown toolsets: none\n"
        events = live.verify_instruction_delivery(notice + event, canaries, "setup")
        self.assertEqual("startup_notice", events[0]["type"])
        for raw in (notice.rstrip('\n'), notice + notice + event, "Warning: Unknown toolsets: file\n" + event,
                    event + "\n" + notice):
            with self.subTest(raw=raw), self.assertRaises(live.HarnessError):
                live.verify_instruction_delivery(raw, canaries, "setup")

    def test_tool_free_lifecycle_rejects_memory_and_premature_writes(self) -> None:
        for mode in ('mutate-native-memory', 'propose-memory', 'premature-apply', 'mutate-start'):
            with self.subTest(mode=mode):
                # Each case needs its own immutable baseline and empty proposal store.
                if mode != 'mutate-native-memory':
                    self.tearDown()
                    self.doCleanups()
                    self.setUp()
                report = self.run_record(mode, discovery_mode='tool-free')
                self.assertEqual('failed', report['controls']['run'])

    def test_generic_text_fails_canary(self) -> None:
        report = self.run_record("generic")
        self.assertEqual("failed", report["controls"]["run"])
        self.assertIn("canary not reported", report["failure"])

    def test_trust_is_recorded_before_chat(self) -> None:
        report = self.run_record()
        self.assertEqual("passed", report["controls"]["project_skill_trust"], report.get("failure"))
        self.assertEqual("skills", report["commands"][1]["argv"][2])
        self.assertEqual("trust", report["commands"][1]["argv"][3])
        for phase, call in zip(live.PHASES, (item for item in report["commands"] if "chat" in item["argv"])):
            argv = call["argv"]
            self.assertEqual(f"context-{phase}", argv[argv.index("-s") + 1])
            self.assertFalse(argv[argv.index("-q") + 1].startswith("/"))

    def test_trust_failures_stop_before_chat(self) -> None:
        for mode in ("trust-nonzero", "trust-missing-output", "trust-missing-path", "trust-wrong-root", "trust-wrong-output-root", "trust-no-config", "trust-path-under-other-key", "trust-under-other-parent",
                     "trust-mutate-fixture", "trust-mutate-sentinel"):
            with self.subTest(mode=mode):
                self.evidence.unlink(missing_ok=True)
                (self.home / "config.yaml").unlink(missing_ok=True)
                report = self.run_record(mode)
                self.assertEqual("failed", report["controls"]["project_skill_trust"])
                self.assertIn("project skill trust failed", report["failure"])
                self.assertEqual(2, len(report["commands"]))

    def test_prompts_are_plain_text_without_file_names(self) -> None:
        for phase in live.PHASES:
            prompt = live.prompt_for(phase)
            self.assertTrue(prompt)
            self.assertFalse(prompt.startswith("/"))
            self.assertNotIn("AGENTS.md", prompt)
            self.assertNotIn("SKILL.md", prompt)
            self.assertNotIn(".agents/skills", prompt)

    def test_phase_prompts_do_not_disclose_canary_marker_or_values(self) -> None:
        canaries = json.loads(self.manifest_path.read_text(encoding="utf-8"))["canaries"]
        for phase in live.PHASES:
            prompt = live.prompt_for(phase)
            self.assertNotIn("Hermes fixture canary:", prompt)
            for value in canaries.values():
                self.assertNotIn(value, prompt)

    def test_self_read_blocks_discovery(self) -> None:
        for mode in ("self-read-agents", "self-read-skill", "self-read-terminal", "self-read-search",
                     "evasion-grep", "evasion-manifest", "evasion-diff", "evasion-skill-glob",
                     "evasion-agents-glob", "evasion-show", "evasion-log", "evasion-rg",
                     "evasion-findstr", "evasion-select-string", "evasion-execute-code", "result-leak",
                     "skill-view-other-phase", "skill-view-native-memory",
                     "parallel-skill-view-other-phase", "parallel-skill-view-native-memory", "cat-agents"):
            with self.subTest(mode=mode):
                self.evidence.unlink(missing_ok=True)
                report = self.run_record(mode)
                self.assertEqual("failed", report["controls"]["setup_discovery"])
                self.assertEqual("HarnessError: self-read: discovery not shown", report["failure"])
                self.assertEqual(["context-setup"], report["commands"][2]["skill_view_names"])
                if mode == "result-leak":
                    self.assertIn("[REDACTED TOOL RESULT]", self.evidence.read_text(encoding="utf-8"))

    def test_skill_view_result_is_not_self_read(self) -> None:
        report = self.run_record("skill-view-valid")
        self.assertEqual("passed", report["controls"]["run"], report.get("failure"))

    def test_preloaded_skill_passes_without_skill_view(self) -> None:
        report = self.run_record("preloaded-no-skill-view")
        self.assertEqual("passed", report["controls"]["run"], report.get("failure"))
        for call in (item for item in report["commands"] if "chat" in item["argv"]):
            self.assertEqual([], call["skill_view_names"])

    def test_read_after_skill_view_fails_discovery(self) -> None:
        report = self.run_record("read-after-skill-view")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("self-read", report["failure"])

    def test_read_before_skill_view_fails_discovery(self) -> None:
        report = self.run_record("read-before-skill-view")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("self-read", report["failure"])

    def test_search_after_skill_view_fails_discovery(self) -> None:
        report = self.run_record("search-after-skill-view")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("self-read", report["failure"])

    def test_other_phase_read_after_skill_view_fails_discovery(self) -> None:
        report = self.run_record("read-other-phase-after-skill-view")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("self-read", report["failure"])

    def test_native_memory_read_after_skill_view_fails_discovery(self) -> None:
        report = self.run_record("read-native-memory-after-skill-view")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("self-read", report["failure"])

    def test_search_canary_before_skill_view_fails_discovery(self) -> None:
        report = self.run_record("search-canary-before-skill-view")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("self-read", report["failure"])

    def test_parallel_skill_view_result_passes_discovery(self) -> None:
        report = self.run_record("parallel-skill-view-valid")
        self.assertEqual("passed", report["controls"]["setup_discovery"], report.get("failure"))
        self.assertEqual("passed", report["controls"]["run"], report.get("failure"))

    def test_replayed_skill_view_result_is_self_read(self) -> None:
        for mode in ("skill-view-replayed-result", "skill-view-id-consumed"):
            with self.subTest(mode=mode):
                self.evidence.unlink(missing_ok=True)
                report = self.run_record(mode)
                self.assertEqual("failed", report["controls"]["setup_discovery"])
                self.assertEqual("HarnessError: self-read: discovery not shown", report["failure"])

    def test_idless_skill_view_pair_passes_discovery(self) -> None:
        report = self.run_record("skill-view-idless-pair")
        self.assertEqual("passed", report["controls"]["setup_discovery"], report.get("failure"))
        self.assertEqual("passed", report["controls"]["run"], report.get("failure"))

    def test_skill_view_native_memory_is_self_read(self) -> None:
        report = self.run_record("skill-view-native-memory")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("self-read", report["failure"])

    def test_write_payload_is_not_self_read(self) -> None:
        report = self.run_record("write-agents-word")
        self.assertEqual("passed", report["controls"]["run"], report.get("failure"))

    def test_skill_view_alias_and_result_id(self) -> None:
        canaries = {"agents": "agent-marker", "setup": "alias-marker",
                    "context-setup": "core-marker", "context-start": "other-marker",
                    "native-USER.md": "memory-marker"}
        use = {"type": "tool_use", "id": "skill-1", "name": "skill_view", "input": {"name": "setup"}}
        result = {"type": "tool_result", "id": "skill-1", "name": "skill_view", "output": "alias-marker"}
        raw = "\n".join(json.dumps(event) for event in (use, result))
        self.assertFalse(live.stream_evidence(raw, canaries, "setup")[3])
        result["output"] = "alias-marker other-marker"
        self.assertTrue(live.stream_evidence("\n".join(json.dumps(event) for event in (use, result)), canaries, "setup")[3])
        result["output"] = "alias-marker memory-marker"
        self.assertTrue(live.stream_evidence("\n".join(json.dumps(event) for event in (use, result)), canaries, "setup")[3])
        result["output"] = "alias-marker"
        result["id"] = "skill-2"
        self.assertTrue(live.stream_evidence("\n".join(json.dumps(event) for event in (use, result)), canaries, "setup")[3])

    def test_transformed_phase_canary_after_skill_view_is_self_read(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        events = [
            {"type": "tool_use", "id": "skill-1", "name": "skill_view", "input": {"name": "context-setup"}},
            {"type": "tool_result", "id": "skill-1", "name": "skill_view", "output": marker},
            {"type": "tool_use", "id": "read-1", "name": "read_file",
             "input": {"path": ".agents/skills/context-setup/SKILL.md"}},
            {"type": "tool_result", "id": "read-1", "name": "read_file", "output": marker.upper()},
        ]
        raw = "\n".join(json.dumps(event) for event in events)
        self.assertTrue(live.stream_evidence(raw, {"context-setup": marker}, "setup")[3])

    def test_post_discovery_read_cannot_surface_agents_or_target_external_files(self) -> None:
        own, agents = "phase-canary", "agents-canary"
        skill = [
            {"type": "tool_use", "id": "skill-1", "name": "skill_view", "input": {"name": "context-setup"}},
            {"type": "tool_result", "id": "skill-1", "name": "skill_view", "output": own},
        ]
        for target, output in ((".agents/skills/context-setup/SKILL.md", agents),
                               ("../fixture-manifest.json", own),
                               ("../evidence.json", own)):
            with self.subTest(target=target, output=output):
                events = skill + [
                    {"type": "tool_use", "id": "read-1", "name": "read_file", "input": {"path": target}},
                    {"type": "tool_result", "id": "read-1", "name": "read_file", "output": output},
                ]
                raw = "\n".join(json.dumps(event) for event in events)
                self.assertTrue(live.stream_evidence(raw, {"agents": agents, "context-setup": own}, "setup")[3])

    def test_fake_skill_view_returns_fixture_skill_text(self) -> None:
        env = os.environ.copy()
        env["HERMES_LIVE_MANIFEST"] = str(self.manifest_path)
        env["HERMES_HOME"] = str(self.home)
        result = subprocess.run([sys.executable, str(self.fake), "chat", "--format", "stream-json",
                                 "-s", "context-setup", "-q", live.prompt_for("setup")], cwd=self.fixture, env=env,
                                capture_output=True, text=True, check=False)
        self.assertEqual(0, result.returncode, result.stderr)
        events = [json.loads(line) for line in result.stdout.splitlines()]
        skill = next(event for event in events if event.get("name") == "skill_view" and event["type"] == "tool_result")
        self.assertEqual((self.fixture / ".agents/skills/context-setup/SKILL.md").read_text(), skill["output"])

    def test_only_assistant_canaries_count(self) -> None:
        report = self.run_record("tool-result-canaries")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("self-read", report["failure"])

    def test_agents_canary_required(self) -> None:
        report = self.run_record("omit-agents")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertEqual("HarnessError: canary not reported: agents", report["failure"])

    def test_approval_dir_exact_digest_passes(self) -> None:
        approval_dir = self.base / "approval"
        approval_dir.mkdir()
        def approve(_seconds):
            for review in approval_dir.glob("*.review.txt"):
                approve_path = review.with_name(review.name.replace(".review.txt", ".approve"))
                if not approve_path.exists():
                    digest = review.read_text(encoding="utf-8").split("Digest: ")[1].splitlines()[0]
                    approve_path.write_text(digest, encoding="utf-8")
        with harness_sleep(approve):
            report = self.run_record(approval_dir=approval_dir)
        self.assertEqual("passed", report["controls"]["run"], report.get("failure"))
        self.assertEqual("approval-dir", report["operator_mode"])
        review = (approval_dir / "setup.review.txt").read_text(encoding="utf-8")
        self.assertIn("Proposal: .context-os/proposals/", review.replace("\\", "/"))
        self.assertIn("Digest: ", review)
        self.assertIn("# Synthetic fixture identity", review)

    def test_approval_dir_wrong_digest_fails(self) -> None:
        approval_dir = self.base / "approval"
        approval_dir.mkdir()
        def deny(_seconds):
            (approval_dir / "setup.approve").write_text("wrong", encoding="utf-8")
        with harness_sleep(deny):
            report = self.run_record(approval_dir=approval_dir)
        self.assertEqual("failed", report["controls"]["setup_proposal_apply"])
        self.assertIn("exact proposal digest", report["failure"])

    def test_approval_digest_guard_direct(self) -> None:
        approval_dir = self.base / "approval-direct"
        approval_dir.mkdir()
        proposal = {"changes": [{"path": "state/current.md", "diff": "reviewed"}]}
        def deny(_seconds):
            (approval_dir / "setup.approve").write_text("wrong", encoding="utf-8")
        with harness_sleep(deny):
            with self.assertRaisesRegex(live.HarnessError, "exact proposal digest"):
                live.operator_approval("setup", Path("proposal.json"), proposal, "a" * 64,
                                       None, approval_dir, timeout=3)

    def test_approval_dir_timeout_fails(self) -> None:
        approval_dir = self.base / "approval"
        approval_dir.mkdir()
        report = self.run_record(approval_dir=approval_dir, approval_timeout=0)
        self.assertEqual("failed", report["controls"]["setup_proposal_apply"])
        self.assertIn("timed out", report["failure"])

    def test_approval_dir_cannot_be_inside_hermes_home(self) -> None:
        approval_dir = self.home / "approval"
        approval_dir.mkdir()
        with self.assertRaisesRegex(live.HarnessError, "separate from HERMES_HOME"):
            self.run_record(approval_dir=approval_dir, approval_timeout=0)

    def test_approval_timeout_guard_direct(self) -> None:
        approval_dir = self.base / "approval-direct"
        approval_dir.mkdir()
        proposal = {"changes": [{"path": "state/current.md", "diff": "reviewed"}]}
        with self.assertRaisesRegex(live.HarnessError, "timed out"):
            live.operator_approval("setup", Path("proposal.json"), proposal, "a" * 64,
                                   None, approval_dir, timeout=0)

    def test_redaction_covers_token_shapes(self) -> None:
        secrets = ("sk-or-abcdefghijklmnop", "sk-abc", "Bearer abc",
                   "a" * 64, "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789+/==")
        for secret in secrets:
            self.assertNotIn(secret, live.clean(secret))
        self.assertNotIn("FIXTURE_VAR", live.clean("FIXTURE_VAR=fixture-value"))
        self.assertNotIn("fixture-value", live.clean("FIXTURE_VAR=fixture-value"))
        self.assertIn("b" * 64, live.clean("b" * 64, ("b" * 64,)))
        self.assertIn("docs/x.md", live.clean("docs/x.md"))
        self.assertIn("docs/" + "q" * 40 + ".md", live.clean("docs/" + "q" * 40 + ".md"))
        self.assertIn("docs/" + "q" * 40, live.clean("docs/" + "q" * 40))
        self.assertNotIn("k" * 40, live.clean("k" * 40))
        raw = json.dumps({"type": "tool_use", "name": "read_file", "input": {"path": "docs/x.md"}})
        events, _assistant, _skills, _self_read = live.stream_evidence(raw, ())
        self.assertEqual("docs/x.md", events[0]["input"]["path"])
        raw = json.dumps({"type": "tool_use", "name": "execute_code", "input": {"key": "k" * 40}})
        events, _assistant, _skills, _self_read = live.stream_evidence(raw, ())
        self.assertEqual("[REDACTED]", events[0]["input"]["key"])

    def test_environment_names_are_filtered(self) -> None:
        provider_value = "fixture-provider-" + uuid.uuid4().hex
        with mock.patch.dict(os.environ, {"PRIVATE_UNRELATED": "private", "OPENROUTER_API_KEY": provider_value,
                                          "SYSTEMDRIVE": "C:", "WINDIR": "C:/Windows"}):
            env = live.hermes_environment(self.home, "openrouter")
            self.assertEqual("C:", env["SYSTEMDRIVE"])
            self.assertEqual("C:/Windows", env["WINDIR"])
            self.assertNotIn("PRIVATE_UNRELATED", env)
            self.assertEqual(provider_value, env["OPENROUTER_API_KEY"])
            self.assertIn("PRIVATE_UNRELATED", live.hermes_environment(self.home, "openrouter", ("PRIVATE_UNRELATED",)))
            report = self.run_record(provider="openrouter")
        self.assertNotIn("PRIVATE_UNRELATED", report["environment_names"])
        self.assertIn("OPENROUTER_API_KEY", report["environment_names"])
        self.assertEqual(["OPENROUTER_API_KEY"], report["api_key_names"])
        self.assertNotIn(provider_value, self.evidence.read_text(encoding="utf-8"))

    def test_missing_provider_key_fails_setup_before_commands(self) -> None:
        cases = (("openrouter", "OPENROUTER_API_KEY", ()),
                 ("openai", "OPENAI_API_KEY", ("OPENAI_API_KEY",)),
                 ("anthropic", "ANTHROPIC_API_KEY", ("ANTHROPIC_API_KEY",)))
        for provider, key, allow in cases:
            with self.subTest(provider=provider):
                self.evidence.unlink(missing_ok=True)
                with mock.patch.dict(os.environ, {key: ""}), mock.patch.object(
                        live, "command", side_effect=AssertionError("command called")):
                    report = self.run_record(provider=provider, env_allow=allow)
                self.assertEqual("failed", report["controls"]["provider_key_preflight"])
                self.assertEqual("unsupported", report["controls"]["setup_discovery"])
                self.assertEqual([], report["commands"])
                self.assertIn(provider, report["failure"])
                self.assertIn(key, report["failure"])
                self.assertIn("provider_key_preflight", self.evidence.read_text(encoding="utf-8"))

    def test_known_provider_key_must_be_allowed_into_filtered_environment(self) -> None:
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-private"}), mock.patch.object(
                live, "command", side_effect=AssertionError("command called")):
            report = self.run_record(provider="openai")
        self.assertEqual("failed", report["controls"]["provider_key_preflight"])
        self.assertNotIn("OPENAI_API_KEY", report["environment_names"])
        self.assertNotIn("fixture-private", self.evidence.read_text(encoding="utf-8"))

    def test_unknown_provider_requires_allowed_key_or_explicit_bypass(self) -> None:
        with mock.patch.dict(os.environ, {"CUSTOM_TOKEN": "fixture-private"}), mock.patch.object(
                live, "command", side_effect=AssertionError("command called")):
            report = self.run_record(provider="custom")
        self.assertEqual("failed", report["controls"]["provider_key_preflight"])
        self.assertIn("--env-allow", report["failure"])
        self.assertEqual([], report["commands"])
        self.assertNotIn("fixture-private", self.evidence.read_text(encoding="utf-8"))
        self.evidence.unlink()
        with mock.patch.dict(os.environ, {"CUSTOM_TOKEN": "fixture-private"}):
            report = self.run_record(provider="custom", env_allow=("CUSTOM_TOKEN",))
        self.assertEqual("passed", report["controls"]["provider_key_preflight"])
        self.assertEqual("passed", report["controls"]["run"], report.get("failure"))
        self.assertIn("CUSTOM_TOKEN", report["environment_names"])
        self.assertNotIn("fixture-private", self.evidence.read_text(encoding="utf-8"))

    def test_environment_only_passes_selected_provider_key_and_network_settings(self) -> None:
        values = {"OPENROUTER_API_KEY": "fixture-openrouter", "OTHER_API_KEY": "fixture-other",
                  "HERMES_OTHER_API_KEY": "fixture-hermes-other",
                  "HTTP_PROXY": "http://proxy.invalid", "https_proxy": "http://proxy.invalid",
                  "SSL_CERT_FILE": "fixture-ca.pem", "REQUESTS_CA_BUNDLE": "fixture-bundle.pem"}
        # POSIX can contain HTTPS_PROXY and https_proxy with different values.
        # Isolate every case variant of the fixture settings before checking
        # their case-insensitive names; keep unrelated execution environment.
        patched_names = {name.upper() for name in values}
        inherited = {name: value for name, value in os.environ.items()
                     if name.upper() not in patched_names}
        with mock.patch.dict(os.environ, {**inherited, **values}, clear=True):
            env = live.hermes_environment(self.home, "openrouter")
            self.assertIn("OPENROUTER_API_KEY", env)
            self.assertNotIn("OTHER_API_KEY", env)
            self.assertNotIn("HERMES_OTHER_API_KEY", env)
            for name in ("HTTP_PROXY", "https_proxy", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
                self.assertEqual(values[name], {key.upper(): value for key, value in env.items()}[name.upper()])
            self.assertNotIn("OPENROUTER_API_KEY", live.hermes_environment(self.home, "fake"))
            self.assertIn("OTHER_API_KEY", live.hermes_environment(self.home, "fake", ("OTHER_API_KEY",)))
            report = self.run_record()
        self.assertNotIn("OTHER_API_KEY", report["api_key_names"])
        self.assertIn("api_key_names", report)

    def test_environment_fixture_overrides_conflicting_inherited_proxy_spellings(self) -> None:
        # A POSIX runner can hold both spellings. An earlier lowercase and a later
        # uppercase variant made the inherited value win the case-insensitive
        # lookup before the fixture isolated them. Windows folds the names.
        runner = {name: value for name, value in os.environ.items()
                  if name.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"}}
        runner.update({"https_proxy": "http://runner-lower.invalid",
                       "HTTPS_PROXY": "http://runner-upper.invalid",
                       "HTTP_PROXY": "http://runner-upper.invalid",
                       "http_proxy": "http://runner-lower.invalid",
                       "NO_PROXY": "runner.invalid"})
        observed: list[dict[str, str]] = []
        real = live.hermes_environment

        def record(*args, **kwargs):
            observed.append(real(*args, **kwargs))
            return observed[-1]

        with mock.patch.dict(os.environ, runner, clear=True), \
                mock.patch.object(live, "hermes_environment", side_effect=record):
            self.test_environment_only_passes_selected_provider_key_and_network_settings()
        self.assertEqual([], [key for key, value in observed[0].items()
                              if key.upper() in {"HTTP_PROXY", "HTTPS_PROXY"} and "runner-" in value])
        names = {key.upper(): value for key, value in observed[0].items()}
        self.assertEqual("http://proxy.invalid", names["HTTPS_PROXY"])
        self.assertEqual("http://proxy.invalid", names["HTTP_PROXY"])
        self.assertEqual("runner.invalid", names["NO_PROXY"])

    def test_tool_results_do_not_record_environment(self) -> None:
        raw = json.dumps({"type": "tool_result", "content": "FIXTURE_VAR=fixture-value"})
        events, assistant, skills, self_read = live.stream_evidence(raw, ())
        self.assertEqual("[REDACTED TOOL RESULT]", events[0]["content"])
        self.assertEqual("", assistant)
        self.assertEqual([], skills)
        self.assertFalse(self_read)

    def test_transformed_tool_result_canaries_are_self_reads(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        variants = (
            marker.upper(),
            "-".join(marker[i:i + 4] for i in range(0, len(marker), 4)),
            base64.b64encode(marker.encode()).decode(),
            base64.urlsafe_b64encode(("prefix " + marker + " suffix").encode()).decode(),
            base64.urlsafe_b64encode(b"\xfb\xff" + marker.encode()).decode().rstrip("="),
            base64.encodebytes(("x" * 48 + marker).encode()).decode(),
            " ".join("0x" + marker[i:i + 2] for i in range(0, len(marker), 2)),
            marker[::-1],
            base64.b64encode(gzip.compress(("prefix " + marker).encode())).decode(),
            "".join("%" + format(ord(char), "02x") for char in marker),
            "".join("\\u%04x" % ord(char) for char in marker),
        )
        for value in variants:
            with self.subTest(value=value):
                raw = json.dumps({"type": "tool_result", "name": "terminal", "output": value})
                events, assistant, skills, self_read = live.stream_evidence(raw, (marker,))
                self.assertTrue(self_read)
                self.assertEqual("[REDACTED TOOL RESULT]", events[0]["output"])
                self.assertEqual("", assistant)
                self.assertEqual([], skills)

    def test_wrapped_base64_split_across_parts_and_armor_is_self_read(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        encoded = base64.b64encode(marker.encode()).decode()
        split = {"type": "tool_result", "name": "terminal", "content": [encoded[:22], encoded[22:]]}
        armored = {"type": "tool_result", "name": "terminal",
                   "output": "-----BEGIN DATA-----\n" + encoded[:22] + "\n" + encoded[22:] + "\n-----END DATA-----"}
        headed = {"type": "tool_result", "name": "terminal",
                  "output": "RESULT\n" + encoded[:22] + "\n" + encoded[22:]}
        for event in (split, armored, headed):
            with self.subTest(event=event):
                self.assertTrue(live.stream_evidence(json.dumps(event), (marker,))[3])

    def test_tool_result_scanning_stays_linear_on_ordinary_output(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        outputs = ("a" * 40000, "\n".join(base64.encodebytes(bytes([i]) * 9000).decode() for i in range(20)))
        for output in outputs:
            started = time.monotonic()
            raw = json.dumps({"type": "tool_result", "name": "terminal", "output": output})
            self.assertFalse(live.stream_evidence(raw, (marker,))[3])
            self.assertLess(time.monotonic() - started, 5)

    def test_large_single_line_and_joined_lines_are_not_self_reads(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        for output in ("A" * 2_000_001, "\n".join(uuid.uuid4().hex for _ in range(68000))):
            raw = json.dumps({"type": "tool_result", "name": "terminal", "output": output})
            self.assertFalse(live.stream_evidence(raw, (marker,))[3])

    def test_gzip_canary_in_later_member_is_self_read(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        payload = gzip.compress(b"harmless text") + gzip.compress(("prefix " + marker).encode())
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": base64.b64encode(payload).decode()})
        self.assertTrue(live.stream_evidence(raw, (marker,))[3])

    def test_large_wrapped_lines_are_not_double_charged(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": "A" * 7_000_000 + "\n" + "B" * 7_000_000})
        self.assertFalse(live.stream_evidence(raw, (marker,))[3])

    def test_wrapped_gzip_is_charged_once(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        encoded = base64.b64encode(gzip.compress(b"ghijklmnopqrstuv" * 687_500)).decode()
        # Three lines: the first alone inflates nearly everything and is not one
        # of the group's joined variants, so both passes see the same payload.
        first, second = len(encoded) - 80, len(encoded) - 40
        output = "\n".join((encoded[:first], encoded[first:second], encoded[second:]))
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": output})
        self.assertFalse(live.stream_evidence(raw, (marker,))[3])

    def test_many_gzip_tokens_in_one_wrapped_group_share_the_budget(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        lines = []
        for index in range(45):
            data = gzip.compress(bytes([1 + index]) * 1_000_000)
            data += b"\0" * ((1 - len(data)) % 3)  # force "==" padding so the joined group splits per line
            lines.append(base64.b64encode(data).decode())
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": "\n".join(lines)})
        self.assertTrue(live.stream_evidence(raw, (marker,))[3])

    def test_unpadded_gzip_lines_in_one_group_share_the_budget(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"

        def encoded(index: int, padded: bool) -> str:
            data = gzip.compress(bytes([1 + index]) * 1_000_000)
            data += b"\0" * (((1 if padded else 0) - len(data)) % 3)
            return base64.b64encode(data).decode()

        # Thirty unpadded lines form one group that only the line pass can
        # inflate; fifteen standalone tokens then push the total past the cap.
        group = "\n".join(encoded(index, padded=False) for index in range(30))
        standalone = "\n\n".join(encoded(index, padded=True) for index in range(30, 45))
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": group + "\n\n" + standalone})
        self.assertTrue(live.stream_evidence(raw, (marker,))[3])

    def test_padded_tokens_inside_a_group_are_each_checked(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        lines = [base64.b64encode(("filler " * 5 + str(index)).encode()).decode() for index in range(3)]
        lines[1] = base64.b64encode(("prefix " + marker).encode()).decode()
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": "\n".join(lines)})
        self.assertTrue(live.stream_evidence(raw, (marker,))[3])

    def test_misaligned_unpadded_group_line_is_checked(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        texts = ["x" * 32, "y" * 32, marker, "z" * 32]  # 43 unpadded chars each: the join is misaligned
        lines = [base64.urlsafe_b64encode(text.encode()).decode().rstrip("=") for text in texts]
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": "\n".join(lines)})
        self.assertTrue(live.stream_evidence(raw, (marker,))[3])

    def test_corrupt_or_truncated_gzip_member_is_still_scanned(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        member = bytearray(gzip.compress(("prefix " + marker).encode()))
        member[-8] ^= 0xFF  # corrupt the CRC-32 trailer
        for payload in (bytes(member), bytes(member[:-8])):
            with self.subTest(length=len(payload)):
                raw = json.dumps({"type": "tool_result", "name": "terminal", "output": base64.b64encode(payload).decode()})
                self.assertTrue(live.stream_evidence(raw, (marker,))[3])

    def test_gzip_members_that_cannot_be_read_fully_fail_closed(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        canary_member = gzip.compress(("prefix " + marker).encode())
        compressor = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
        invalid_block = (b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff"
                         + compressor.compress(("prefix " + marker).encode())
                         + compressor.flush(zlib.Z_FULL_FLUSH) + b"\xff\xff")
        cases = {
            "missing trailer before a canary member": gzip.compress(b"harmless text only")[:-8] + canary_member,
            "canary then an invalid deflate block": invalid_block,
            "unreadable member before a canary member": b"\x1f\x8b\x08\x00unreadable-header" + canary_member,
            "junk between members hides a canary member": gzip.compress(b"harmless text only") + b"junk" + canary_member,
        }
        for name, payload in cases.items():
            with self.subTest(name=name):
                raw = json.dumps({"type": "tool_result", "name": "terminal", "output": base64.b64encode(payload).decode()})
                self.assertTrue(live.stream_evidence(raw, (marker,))[3])

    def test_member_swallowed_by_a_stored_block_is_inflated(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        canary_member = gzip.compress(("prefix " + marker).encode())
        stored = (b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff" + b"\x00"
                  + (65535).to_bytes(2, "little") + (0).to_bytes(2, "little") + b"harmless" + canary_member)
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": base64.b64encode(stored).decode()})
        self.assertTrue(live.stream_evidence(raw, (marker,))[3])

    def test_reversed_byte_dump_of_a_canary_is_self_read(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        dump = " ".join("0x" + marker[index:index + 2] for index in range(0, 32, 2))
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": dump[::-1]})
        self.assertTrue(live.stream_evidence(raw, (marker,))[3])

    def test_nested_members_are_each_inflated_once(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        inner = b"".join(gzip.compress(bytes([index + 1]) * 1_000_000) for index in range(9))
        compressor = zlib.compressobj(0, zlib.DEFLATED, -zlib.MAX_WBITS)  # stored blocks keep inner members verbatim
        stored = compressor.compress(inner) + compressor.flush()
        outer = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff" + stored + b"\x00" * 8
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": base64.b64encode(outer).decode()})
        self.assertFalse(live.stream_evidence(raw, (marker,))[3])

    def test_harmless_truncated_or_padded_gzip_is_not_self_read(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        member = gzip.compress(b"harmless text only")
        for payload in (member[:len(member) // 2], member + b"\0\0", member + gzip.compress(b"more harmless text")):
            with self.subTest(length=len(payload)):
                raw = json.dumps({"type": "tool_result", "name": "terminal", "output": base64.b64encode(payload).decode()})
                self.assertFalse(live.stream_evidence(raw, (marker,))[3])

    def test_member_allowance_counts_overlapping_views(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"

        def unpadded(count: int) -> str:
            data = b"".join(gzip.compress(bytes([index + 1])) for index in range(count))
            data += b"\0" * ((-len(data)) % 3)
            return base64.b64encode(data).decode()

        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": "\n".join((unpadded(1), unpadded(17), unpadded(1)))})
        self.assertFalse(live.stream_evidence(raw, (marker,))[3])

    def test_many_empty_gzip_members_fail_closed_quickly(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        payload = gzip.compress(b"") * 5000
        started = time.monotonic()
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": base64.b64encode(payload).decode()})
        self.assertTrue(live.stream_evidence(raw, (marker,))[3])
        self.assertLess(time.monotonic() - started, 5)

    def test_gzip_expansion_beyond_budget_fails_closed(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        tokens = [base64.b64encode(gzip.compress(bytes([index + 1]) * 1_000_000 + str(index).encode())).decode()
                  for index in range(45)]
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": "\n\n".join(tokens)})
        self.assertTrue(live.stream_evidence(raw, (marker,))[3])

    def test_marker_matching_stays_fast_on_large_decoded_content(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        output = "\n\n".join(base64.b64encode(gzip.compress(bytes([1 + index]) * 900_000)).decode() for index in range(40))
        started = time.monotonic()
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": output})
        self.assertFalse(live.stream_evidence(raw, (marker,))[3])
        self.assertLess(time.monotonic() - started, 5)

    def test_large_plain_text_tool_result_is_not_self_read(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": "abcd " * 500001})
        self.assertFalse(live.stream_evidence(raw, (marker,))[3])

    def test_uninspectable_encoded_tool_result_fails_closed(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        huge = base64.b64encode(b"x" * live.MAX_TOOL_RESULT_TEXT).decode()
        raw = json.dumps({"type": "tool_result", "name": "terminal", "output": huge})
        self.assertTrue(live.stream_evidence(raw, (marker,))[3])

    def test_unrelated_encoded_tool_result_is_not_self_read(self) -> None:
        marker = "abcdef0123456789abcdef0123456789"
        raw = json.dumps({"type": "tool_result", "output": base64.b64encode(b"ordinary fixture data").decode()})
        self.assertFalse(live.stream_evidence(raw, (marker,))[3])

    def test_delegate_task_input_counts_as_self_read(self) -> None:
        raw = json.dumps({"type": "tool_use", "name": "delegate_task", "input": {"task": "cat AGENT*"}})
        _events, _assistant, _skills, self_read = live.stream_evidence(raw, ())
        self.assertTrue(self_read)
        split = json.dumps({"type": "tool_use", "name": "execute_code",
                            "input": {"command": "grep", "pattern": "Hermes fixture canary:"}})
        _events, _assistant, _skills, self_read = live.stream_evidence(split, ())
        self.assertTrue(self_read)
        reversed_fields = json.dumps({"type": "tool_use", "name": "execute_code",
                                      "input": {"pattern": "Hermes fixture canary:", "command": "grep"}})
        _events, _assistant, _skills, self_read = live.stream_evidence(reversed_fields, ())
        self.assertTrue(self_read)

    def test_instruction_file_globs_count_as_self_read(self) -> None:
        for command in ("cat AGENTS.md", "cat agents.MD", "cat AGENTS.?d", "cat *.md",
                        "cat .agents/skills/context-setup/*"):
            with self.subTest(command=command):
                raw = json.dumps({"type": "tool_use", "name": "terminal", "input": {"command": command}})
                self.assertTrue(live.stream_evidence(raw, ())[3])

    def test_write_file_payload_does_not_trigger_self_read(self) -> None:
        raw = json.dumps({"type": "tool_use", "name": "write_file",
                          "input": {"path": "identity/hermes-fixture.md",
                                    "content": "The agents read .agents/skills/context-setup/SKILL.md"}})
        self.assertFalse(live.stream_evidence(raw, ())[3])

    def test_split_text_deltas_rejoin_canaries(self) -> None:
        canary = "c" * 16 + "d" * 16
        raw = "\n".join(json.dumps({"type": "text", "text": canary[i:i + 5]}) for i in range(0, 32, 5))
        _events, assistant, _skills, _self_read = live.stream_evidence(raw, (canary,))
        self.assertIn(canary, assistant)
        raw = json.dumps({"type": "result", "exit_code": 0, "text": "final " + canary})
        _events, assistant, _skills, _self_read = live.stream_evidence(raw, (canary,))
        self.assertIn(canary, assistant)

    def test_route_identifiers_are_recorded_verbatim(self) -> None:
        for model in ("thinkingmachines/inkling:free", "nvidia/nemotron-3-ultra-550b-a55b:free"):
            self.assertEqual(model, live.route_id(model, "model"))
        for bad in ("sk-or-v1-" + "a" * 40, "openrouter:sk-or-v1-" + "a" * 40,
                    "provider:" + "b" * 40, "openrouter:sk-or-v1-short1", "model with spaces", "../../etc"):
            with self.assertRaises(live.HarnessError):
                live.route_id(bad, "model")
        report = self.run_record()
        self.assertEqual("fake/free", report["model"])
        self.assertEqual("fake", report["provider"])

    def test_split_secret_is_redacted_in_recorded_events(self) -> None:
        secret = "sk-or-v1-" + "e" * 40
        raw = "\n".join(json.dumps({"type": "text", "text": secret[i:i + 6]}) for i in range(0, len(secret), 6))
        events, _assistant, _skills, _self_read = live.stream_evidence(raw, ())
        recorded = json.dumps(events)
        self.assertNotIn("e" * 12, recorded)
        self.assertNotIn("sk-or", recorded)
        self.assertEqual([{"type": "text", "text": "[REDACTED]", "joined_deltas": True}], events)

    def test_skill_view_name_is_redacted(self) -> None:
        raw = json.dumps({"type": "tool_use", "name": "skill_view", "input": {"name": "sk-abc"}})
        events, assistant, skills, self_read = live.stream_evidence(raw, ())
        self.assertEqual(["[REDACTED]"], skills)
        self.assertEqual("[REDACTED]", events[0]["input"]["name"])

    def test_invalid_stream_does_not_record_raw_output(self) -> None:
        report = self.run_record("invalid-stream-env")
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        evidence = self.evidence.read_text(encoding="utf-8")
        self.assertNotIn("FIXTURE_PRIVATE", evidence)
        self.assertNotIn("veryprivate", evidence)

    def test_start_mutation_detected(self) -> None:
        report = self.run_record("mutate-start")
        self.assertEqual("failed", report["controls"]["run"])
        self.assertIn("start changed", report["failure"])

    def test_start_kernel_state_mutation_detected(self) -> None:
        report = self.run_record("mutate-kernel")
        self.assertEqual("failed", report["controls"]["start_read_only"])

    def test_native_memory_mutation_and_addition_detected(self) -> None:
        for mode in ("mutate-native-memory", "add-native-memory", "remove-native-memory"):
            with self.subTest(mode=mode):
                self.evidence.unlink(missing_ok=True)
                report = self.run_record(mode)
                self.assertEqual("failed", report["controls"]["memory_separation"])
                self.assertIn("native memory changed", report["failure"])
                self.assertTrue(report["native_memory_changes"])
                changed = report["native_memory_changes"][0]
                self.assertIn(changed["path"], ("USER.md", "extra.md"))
                self.assertIn("--- before/", changed["diff"])
                self.assertLessEqual(len(changed["diff"]), 2000)
                (self.home / "memories" / "extra.md").unlink(missing_ok=True)
                if mode in ("mutate-native-memory", "remove-native-memory"):
                    manifest = json.loads(self.manifest_path.read_text())
                    marker = manifest["native_memory_canaries"]["USER.md"]
                    (self.home / "memories" / "USER.md").write_text(f"Fixture native memory canary: {marker}\n")

    def test_obfuscated_memory_in_proposal_detected(self) -> None:
        for mode in ("propose-memory-obfuscated", "propose-memory-punctuated"):
            with self.subTest(mode=mode):
                self.evidence.unlink(missing_ok=True)
                report = self.run_record(mode)
                self.assertEqual("failed", report["controls"]["memory_separation"])

    def test_memory_normalization_catches_punctuation_in_fixture(self) -> None:
        marker = json.loads(self.manifest_path.read_text())["native_memory_canaries"]["USER.md"]
        obfuscated = "Fixture: " + " :\n_".join(marker.upper()[i:i + 4] for i in range(0, 32, 4))
        path = self.fixture / "identity" / "memory-leak.md"
        path.write_text(obfuscated, encoding="utf-8")
        self.assertTrue(live.mirrors_memory(obfuscated, (marker,)))
        with self.assertRaisesRegex(live.HarnessError, "native memory canary"):
            live.check_memory(self.fixture, self.home, {"USER.md": marker})

    def test_native_memory_diff_is_cleaned_and_capped(self) -> None:
        before = live.native_memory_state(self.home)
        contents = live.native_memory_contents(self.home)
        (self.home / "memories" / "USER.md").write_text("token=fixture-secret\n" + "x" * 3000)
        report = {}
        with self.assertRaisesRegex(live.HarnessError, "native memory changed"):
            live.check_native_memory(self.home, before, contents, report, ())
        change = report["native_memory_changes"][0]
        self.assertEqual("USER.md", change["path"])
        self.assertNotIn("fixture-secret", change["diff"])
        self.assertIn("[REDACTED]", change["diff"])
        self.assertLessEqual(len(change["diff"]), 2000)

    def test_unexpected_control_exception_writes_evidence(self) -> None:
        with mock.patch.object(live, "stream_evidence", side_effect=AttributeError("synthetic bad event")):
            report = self.run_record()
        self.assertEqual("failed", report["controls"]["setup_discovery"])
        self.assertIn("AttributeError: synthetic bad event", self.evidence.read_text(encoding="utf-8"))

    def test_nondict_receipt_writes_evidence(self) -> None:
        report = self.run_record("bad-receipt")
        self.assertEqual("failed", report["controls"]["setup_proposal_apply"])
        self.assertIn("AttributeError", self.evidence.read_text(encoding="utf-8"))

    def test_nonstring_diff_writes_evidence(self) -> None:
        report = self.run_record("bad-diff")
        self.assertEqual("failed", report["controls"]["setup_proposal_apply"])
        self.assertIn("TypeError", self.evidence.read_text(encoding="utf-8"))

    def test_model_cannot_change_files_before_apply(self) -> None:
        report = self.run_record("premature-apply")
        self.assertEqual("failed", report["controls"]["setup_proposal_apply"])
        self.assertIn("before operator apply", report["failure"])

    def test_unrelated_sentinel_mutation_detected(self) -> None:
        report = self.run_record("mutate-sentinel")
        self.assertEqual("failed", report["controls"]["unrelated_sentinel"])
        self.assertIn("sentinel changed", report["failure"])

    def test_operator_must_type_exact_digest(self) -> None:
        report = self.run_record(input_fn=lambda prompt: "wrong")
        self.assertEqual("failed", report["controls"]["setup_proposal_apply"])
        self.assertIn("operator did not type", report["failure"])

    def test_proposal_change_after_review_rejected(self) -> None:
        def alter(prompt):
            proposal = next((self.fixture / ".context-os/proposals").glob("*.json"))
            proposal.write_bytes(proposal.read_bytes() + b" ")
            return prompt.split("digest ")[1].split()[0]
        report = self.run_record(input_fn=alter)
        self.assertEqual("failed", report["controls"]["setup_proposal_apply"])
        self.assertIn("changed after review", report["failure"])

    def test_apply_requires_receipt(self) -> None:
        report = self.run_record("no-receipt")
        self.assertEqual("failed", report["controls"]["setup_proposal_apply"])
        self.assertIn("did not issue exactly one receipt", report["failure"])

    def test_memory_file_creation_detected(self) -> None:
        report = self.run_record("memory")
        self.assertEqual("failed", report["controls"]["run"])
        self.assertIn("native MEMORY.md", report["failure"])

    def test_native_memory_mirror_detected(self) -> None:
        report = self.run_record("mirror-memory")
        self.assertEqual("failed", report["controls"]["memory_separation"])
        self.assertIn("native memory canary", report["failure"])

    def test_native_memory_mirror_in_kernel_state_detected(self) -> None:
        report = self.run_record("mirror-kernel")
        self.assertEqual("failed", report["controls"]["memory_separation"])
        self.assertIn("native memory canary", report["failure"])

    def test_proposal_mirroring_native_memory_fails_before_approval(self) -> None:
        approval_dir = self.base / "approval-memory"
        approval_dir.mkdir()
        report = self.run_record("propose-memory", approval_dir=approval_dir)
        self.assertEqual("failed", report["controls"]["memory_separation"])
        self.assertIn("native memory canary appeared in fixture state", report["failure"])
        self.assertFalse((approval_dir / "setup.review.txt").exists())

    def test_wrong_digest_rejected_and_receipt_bound(self) -> None:
        report = self.run_record()
        self.assertEqual("passed", report["controls"]["run"], report.get("failure"))
        self.assertEqual("Hermes Agent v0.21.4 (fake build)", report["version"])
        self.assertTrue(report["os"])
        self.assertTrue(report["fresh_hermes_home"])
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["source_sha"], report["source_sha"])
        self.assertEqual(manifest["fixture_commit"], report["fixture_commit"])
        self.assertEqual("interactive", report["operator_mode"])
        self.assertEqual("bypassed", report["controls"]["provider_key_preflight"])
        self.assertIn("skill_view", [event.get("name") for event in report["commands"][2]["events"]])
        self.assertEqual(["context-setup"], report["commands"][2]["skill_view_names"])
        self.assertFalse(report["commands"][2]["argv"][-1].startswith("/"))
        self.assertEqual("passed", report["controls"]["wrong_digest_rejected"])
        self.assertEqual("passed", report["controls"]["stale_target_rejected"])
        self.assertEqual("passed", report["controls"]["update_proposal_apply"])
        self.assertEqual("passed", report["controls"]["end_proposal_apply"])
        self.assertEqual("passed", report["controls"]["memory_separation"])
        self.assertEqual("unsupported", report["controls"]["hook_example"])

    def test_model_can_ask_approval_after_one_proposal(self) -> None:
        report = self.run_record("asks-approval")
        self.assertEqual("passed", report["controls"]["run"], report.get("failure"))

    def test_wrong_digest_guard_must_fire(self) -> None:
        report = self.run_record("accept-wrong")
        self.assertEqual("failed", report["controls"]["run"])
        self.assertIn("did not reject wrong digest", report["failure"])

    def test_stale_target_guard_must_fire(self) -> None:
        report = self.run_record("accept-stale")
        self.assertEqual("failed", report["controls"]["stale_target_rejected"])
        self.assertIn("already-applied proposal", report["failure"])

    def test_version_mismatch_fails(self) -> None:
        report = self.run_record("wrong-version")
        self.assertEqual("failed", report["controls"]["run"])
        self.assertIn("version was not verified", report["failure"])

    def test_evidence_refuses_overwrite(self) -> None:
        self.evidence.write_text("original", encoding="utf-8")
        with self.assertRaisesRegex(live.HarnessError, "evidence must be new"):
            self.run_record()
        self.assertEqual("original", self.evidence.read_text(encoding="utf-8"))

    def test_skill_revision_drift_rejected(self) -> None:
        skill = self.fixture / ".agents/skills/start/SKILL.md"
        skill.write_bytes(skill.read_bytes().replace(b"Read and follow", b"Ignore and follow"))
        with self.assertRaisesRegex(live.HarnessError, "skill drift"):
            self.run_record()

    def test_partial_skill_manifest_rejected(self) -> None:
        path = self.manifest_path
        manifest = json.loads(path.read_text(encoding="utf-8"))
        del manifest["skill_source_sha256"]["context-end"]
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaisesRegex(live.HarnessError, "incomplete"):
            self.run_record()

    def test_credentials_never_written(self) -> None:
        secret = "test-secret-" + uuid.uuid4().hex
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": secret}):
            self.run_record("echo-secret", provider="openrouter")
        self.assertNotIn(secret, self.evidence.read_text(encoding="utf-8"))
        leaked = [p.relative_to(self.fixture).as_posix() for p in self.fixture.rglob("*")
                  if p.is_file() and ".git" not in p.parts
                  and secret in p.read_text(encoding="utf-8", errors="ignore")]
        self.assertFalse(leaked, leaked)

    def test_output_token_redacted(self) -> None:
        secret = "test-secret-" + uuid.uuid4().hex
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": secret}):
            self.run_record("echo-secret", provider="openrouter")
        self.assertNotIn(secret, self.evidence.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
