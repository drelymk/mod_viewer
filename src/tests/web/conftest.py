"""Shared isolated browser fixtures."""

from pathlib import Path
import tempfile

import pytest

from .support import edge_browser  # noqa: F401
from .support import frontend_url  # noqa: F401
from .support import module_context  # noqa: F401
from .support import module_document  # noqa: F401
from .support import module_page  # noqa: F401
from .support import viewer  # noqa: F401


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if report.skipped and item.config.getoption("--require-webgpu") and not hasattr(report, "wasxfail"):
        report.outcome = "failed"
        report.longrepr = f"Required WebGPU validation skipped: {report.longrepr}"
    if report.when == "setup" and report.passed:
        return report
    contexts = getattr(item, "browser_contexts", [])
    directory = None
    for index, context in enumerate(contexts):
        try:
            if report.failed:
                if directory is None:
                    root = item.config.rootpath / ".browser-artifacts"
                    root.mkdir(exist_ok=True)
                    directory = Path(tempfile.mkdtemp(dir=root))
                    report.sections.append(("Browser artifacts", str(directory)))
                for number, page in enumerate(context.pages):
                    page.screenshot(path=directory / f"{index}-{number}.png", timeout=5000)
        except Exception as error:
            report.sections.append(("Screenshot unavailable", str(error)))
        try:
            context.tracing.stop(path=directory / f"{index}.zip" if directory else None)
        except Exception as error:
            report.sections.append(("Trace unavailable", str(error)))
    contexts.clear()
    return report


def pytest_terminal_summary(terminalreporter):
    counts = {}
    for status in ("passed", "failed", "skipped", "error", "xfailed", "xpassed"):
        counts[status] = sum(
            report.nodeid.startswith("src/tests/web/")
            for report in terminalreporter.stats.get(status, ())
        )
    if any(counts.values()):
        terminalreporter.write_line("Browser results: " + ", ".join(
            f"{value} {key}" for key, value in counts.items()
            if value or key in ("passed", "failed", "skipped")))
