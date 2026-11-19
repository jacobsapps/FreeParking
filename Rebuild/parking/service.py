"""Composition root. Building it never inspects or changes iTerm."""
from pathlib import Path
from .adapters import ITerm, Processes
from .model import ParkingError
from .providers import Providers, Shell
from .agents import Claude, Codex
from .codex_rpc import CodexRPC
from .safety import Gate
from .store import Store
from .verifier import Observer
from .workflow import Workflow

DEFAULT_ROOT = Path.home() / 'Library/Application Support/Free Parking/Recovery-v2'


def compose(root=DEFAULT_ROOT, scope_path=None, test_close_response=None, live=False):
    terminal, processes = ITerm(), Processes()
    if scope_path:
        # Developer harness only. Neither module is shipped in the release.
        try:
            from .testing import FixtureTerminal
        except ImportError as error:
            raise ParkingError('Test scoping is unavailable in the release app. It always uses all iTerm windows.') from error
        from test_safety import Scope, ScopedTerminal, ScopedProcesses
        scope = Scope(scope_path)
        root = scope.path.parent / 'rebuild-garage'
        old = Path.home() / 'Library/Application Support/Car Park'
        if root.resolve() == old.resolve() or old.resolve() in root.resolve().parents:
            raise ParkingError('The rebuild cannot use the production garage.')
        if test_close_response:
            from .confirmation_testing import ConfirmingTerminal
            helper = Path(__file__).resolve().parents[2] / ".build/rebuild-close-confirmation"
            terminal = ConfirmingTerminal(scope, terminal, processes, test_close_response, helper)
        outer = ScopedTerminal(scope, terminal)
        processes = ScopedProcesses(scope, outer, processes)
        terminal = FixtureTerminal(scope, outer)
    store = Store(root)
    if live and not scope_path:
        from .native_terminal import NativeITerm
        from .native_processes import KernelProcesses
        records = store.readable()[0]
        legacy = any(r['phase'] != 'returned' and (
            (r['phase'] in ('saved','closing','interrupting') and r['source']['window_id'].isdigit()) or
            any(t['window_id'].isdigit() for t in r['targets'].values())) for r in records)
        terminal, processes = NativeITerm(legacy=legacy), KernelProcesses()
    providers = Providers(Shell(processes), Claude(processes), Codex(processes, CodexRPC()))
    observer = Observer(terminal, processes, providers)
    gate = Gate(store, observer, terminal, providers, mutations_enabled=bool(scope_path) or live, settle=observer.verify_until)
    return store, observer, Workflow(store, observer, gate)

