"""供 run-tests.ps1 使用：用测试框架的结果对象生成计数，不解析控制台文本。"""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import unittest


@contextmanager
def unittest_output(verbose):
    if verbose:
        yield sys.stderr
        return

    # 连同导入、logging 和继承输出的子进程一起静音；保留独立的失败报告流。
    with os.fdopen(os.dup(1), "w", encoding="utf-8", errors="backslashreplace") as report:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), 1)
            os.dup2(sink.fileno(), 2)
        yield report


class CountedResult(unittest.TextTestResult):
    success_count = 0

    def addSuccess(self, test):
        super().addSuccess(test)
        self.success_count += 1


class CompactResult(CountedResult):
    def _exc_info_to_string(self, err, test):
        lines = super()._exc_info_to_string(err, test).splitlines()
        return "\n".join(lines[-8:]) + "\n"


def verify_main_isolation():
    root = Path(os.environ["AIONSHOME_DATA_DIR"]).resolve()
    source = Path.cwd().resolve()
    if root.is_relative_to(source) or not root.is_dir():
        raise RuntimeError("主服务测试必须使用源码树外的临时数据目录")
    import config
    import database

    if not all(
        Path(value).resolve().is_relative_to(root)
        for value in (config.DATA_DIR, config.DB_PATH, database.DB_PATH)
    ):
        raise RuntimeError("主服务测试数据或数据库没有隔离")


def run_unittest(args):
    with unittest_output(args.verbose) as report:
        try:
            verify_main_isolation()
            loader = unittest.TestLoader()
            modules = [name.removesuffix(".py") for name in args.targets]
            suite = loader.loadTestsFromNames(modules)
            result = unittest.TextTestRunner(
                stream=report,
                verbosity=2 if args.verbose else 0,
                resultclass=CountedResult if args.verbose else CompactResult,
                failfast=args.fail_fast,
            ).run(suite)
        except Exception as exc:
            print(f"unittest 初始化失败：{type(exc).__name__}: {exc}", file=report)
            return 1

    failed = len(result.failures) + len(result.errors) + len(result.unexpectedSuccesses)
    skipped = len(result.skipped) + len(result.expectedFailures)
    # 子测试或类级 fixture 错误不一定与 testsRun 一一对应，成功数由框架回调计数。
    write_report(args.report, result.success_count, failed, skipped)
    return 0 if result.wasSuccessful() else 1


def run_pytest(args):
    import pytest

    if args.mode == "pytest":
        verify_main_isolation()

    class Report:
        @pytest.hookimpl(tryfirst=True)
        def pytest_pycollect_makeitem(self, name, obj):
            if args.mode == "pytest" and isinstance(obj, type) and issubclass(obj, unittest.TestCase):
                return []

        @pytest.hookimpl(wrapper=True)
        def pytest_report_teststatus(self):
            category, letter, word = yield
            return (category, letter, word) if args.verbose else (category, "", "")

        @pytest.hookimpl(trylast=True)
        def pytest_sessionfinish(self, session):
            terminal = session.config.pluginmanager.get_plugin("terminalreporter")
            stats = terminal.stats
            write_report(
                args.report,
                len(stats.get("passed", ())),
                sum(len(stats.get(key, ())) for key in ("failed", "error")),
                sum(len(stats.get(key, ())) for key in ("skipped", "xfailed", "xpassed")),
            )

    options = ["-p", "no:cacheprovider", "--basetemp", str(args.report.with_suffix(".tmp"))]
    if args.verbose:
        options += ["-vv", "-s", "--tb=long"]
    else:
        options += ["-q", "--tb=short", "--disable-warnings", "--show-capture=no"]
    if args.fail_fast:
        options.append("-x")
    return pytest.main([*options, *args.targets], plugins=[Report()])


def write_report(path, passed, failed, skipped):
    path.write_text(
        json.dumps({"passed": passed, "failed": failed, "skipped": skipped}),
        encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["unittest", "pytest", "lounge"])
    parser.add_argument("report", type=Path)
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument("targets", nargs="+")
    args = parser.parse_intermixed_args()
    # 脚本在 scripts/，被测模块从调用方指定的工作目录导入。
    sys.path.insert(0, str(Path.cwd()))
    return run_unittest(args) if args.mode == "unittest" else run_pytest(args)


if __name__ == "__main__":
    sys.exit(main())
