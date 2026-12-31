"""在临时的假用户目录里测试扫描和清理，不会碰到真实数据。

    python -m unittest discover -s tests -v
"""
import os
import time
import unittest
from pathlib import Path
from unittest.mock import call, patch
from urllib.parse import quote_from_bytes

from fixtures_cleaner import DAY, FakeHome, write
from aicleaner import artifacts, engine, fsutil, paths, scanner
from aicleaner.rules import AGE_STEPS, PROTECTED_NAMES, RULE_MAP, RULES


def link_directory(target, link):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(target, link)
    else:
        os.symlink(target, link, target_is_directory=True)


class TestRules(FakeHome):
    def test_claude_projects_keeps_memory_and_recent(self):
        proj = self.h(".claude", "projects", "F--demo")
        write(os.path.join(proj, "old.jsonl"), 500, age_days=60)
        write(os.path.join(proj, "new.jsonl"), 500, age_days=1)
        write(os.path.join(proj, "12345678-1234-1234-1234-123456789012", "subagents", "a.jsonl"), 300, 90)
        write(os.path.join(proj, "Memory", "MEMORY.md"), 100, age_days=400)
        write(os.path.join(proj, "notes.txt"), 100, age_days=400)  # 不匹配 pattern，保留

        stats = engine.scan_rule(RULE_MAP["cc_projects"])
        self.assertEqual(stats["total"], 1500)
        self.assertEqual(stats["buckets"][0], 1300)   # 不限时间：全部会话
        self.assertEqual(stats["buckets"][AGE_STEPS.index(30)], 800)    # 30 天前

        r = self.clean("cc_projects", age=30)
        self.assertEqual(r["freed"], 800)
        self.assertFalse(os.path.exists(os.path.join(proj, "old.jsonl")))
        self.assertTrue(os.path.exists(os.path.join(proj, "new.jsonl")))
        self.assertTrue(os.path.exists(os.path.join(proj, "Memory", "MEMORY.md")))
        self.assertTrue(os.path.exists(os.path.join(proj, "notes.txt")))

    def test_old_versions_keep_newest(self):
        vdir = self.h(".local", "share", "claude", "versions")
        for v in ("2.1.9", "2.1.10", "2.0.99"):
            write(os.path.join(vdir, v), 100)
        write(os.path.join(vdir, "2.1.10-rc.1"), 100, age_days=-1)
        r = self.clean("cc_versions")
        self.assertEqual(sorted(os.listdir(vdir)), ["2.1.10"])
        self.assertEqual(r["freed"], 300)

    def test_extension_versions_grouped(self):
        ext = self.h(".vscode", "extensions")
        for name in ("github.copilot-1.2.0", "github.copilot-1.10.0", "ms-python.python-2026.4.0-win32-x64",
                     "anthropic.claude-code-2.0.1"):
            write(os.path.join(ext, name, "package.json"), 50)
        write(os.path.join(ext, "extensions.json"), 10)
        self.clean("vscode_ext_old")
        self.assertEqual(sorted(os.listdir(ext)), ["anthropic.claude-code-2.0.1", "extensions.json",
                                                   "github.copilot-1.10.0",
                                                   "ms-python.python-2026.4.0-win32-x64"])

    def test_codex_sessions_by_file_age(self):
        s = self.h(".codex", "sessions", "2026")
        write(os.path.join(s, "01", "05", "rollout-a.jsonl.zst"), 400, age_days=200)
        write(os.path.join(s, "10", "20", "rollout-b.jsonl"), 400, age_days=2)
        write(os.path.join(s, "10", "20", "keep.sqlite"), 400, age_days=200)
        r = self.clean("cx_sessions", age=30)
        self.assertEqual(r["freed"], 400)
        self.assertFalse(os.path.exists(os.path.join(s, "01")))  # 空目录被清掉
        self.assertTrue(os.path.exists(os.path.join(s, "10", "20", "rollout-b.jsonl")))
        self.assertTrue(os.path.exists(os.path.join(s, "10", "20", "keep.sqlite")))

    def test_chromium_cache_contents_only(self):
        base = paths.expand_one("%APP_SUPPORT%/Cursor")
        write(os.path.join(base, "Cache", "Cache_Data", "f_0001"), 700)
        write(os.path.join(base, "User", "settings.json"), 10)
        self.clean("cursor_cache")
        self.assertTrue(os.path.isdir(os.path.join(base, "Cache")))
        self.assertEqual(os.listdir(os.path.join(base, "Cache")), [])
        self.assertTrue(os.path.exists(os.path.join(base, "User", "settings.json")))

    def test_junction_target_survives(self):
        outside = os.path.join(self.root, "outside")
        write(os.path.join(outside, "precious.bin"), 999)
        npx = os.path.join(self.local, "npm-cache", "_npx")
        write(os.path.join(npx, "abc", "node_modules", "x.js"), 100, age_days=30)
        link = os.path.join(npx, "abc", "node_modules", "linked")
        link_directory(outside, link)
        self.assertTrue(engine.is_safe_target(link))
        self.assertFalse(engine.is_safe_target(os.path.join(link, "precious.bin")))
        os.utime(os.path.join(npx, "abc"), (time.time() - 30 * DAY,) * 2)
        self.clean("npx", age=0)
        self.assertTrue(os.path.exists(os.path.join(outside, "precious.bin")))
        self.assertFalse(os.path.exists(os.path.join(npx, "abc")))

    def test_expand_rejects_linked_parents_but_can_remove_leaf_link(self):
        outside = os.path.join(self.root, "outside")
        precious = os.path.join(outside, "precious.bin")
        write(precious, 999)
        link = self.h(".claude", "cache", "link")
        os.makedirs(os.path.dirname(link))
        link_directory(outside, link)

        self.assertEqual(paths.expand("~/.claude/cache/link/precious.bin"), [])
        self.assertEqual(paths.expand("~/.claude/cache/*/*.bin"), [])
        self.assertFalse(engine.is_safe_target(os.path.join(link, "precious.bin")))
        self.assertEqual(paths.expand("~/.claude/cache/*"), [link])
        self.assertTrue(engine.is_safe_target(link))
        self.assertEqual(self.clean("cc_cache")["removed"], 1)
        self.assertFalse(os.path.lexists(link))
        self.assertEqual(Path(precious).read_bytes(), b"x" * 999)

    def test_safety_guard(self):
        self.assertFalse(engine.is_safe_target(self.home))
        self.assertFalse(engine.is_safe_target(self.local))
        self.assertFalse(engine.is_safe_target(self.roaming))
        os.makedirs(self.h(".claude"), exist_ok=True)
        self.assertFalse(engine.is_safe_target(self.h(".claude")))   # 用户目录下第一层文件夹
        self.assertTrue(engine.is_safe_target(self.h(".claude", "debug")))
        self.assertFalse(engine.is_safe_target(os.path.join(self.root, "elsewhere", "a", "b")))

    def test_protected_names_skipped(self):
        write(self.h(".claude", "cache", "settings.json"), 10)
        write(self.h(".claude", "cache", "changelog.md"), 10)
        self.clean("cc_cache")
        self.assertTrue(os.path.exists(self.h(".claude", "cache", "settings.json")))
        self.assertFalse(os.path.exists(self.h(".claude", "cache", "changelog.md")))

    def test_file_age_skips_nested_protected_files_and_codex_memories(self):
        root = Path(self.h(".codex", "log", "archive", "session"))
        protected = [root / "nested" / name.upper() for name in PROTECTED_NAMES]
        protected.extend(root / name for name in (
            "state.sqlite", "state.sqlite-wal", "data.sqlite3", "memories/child/notes.md",
            "Memories-old/backup.txt", "AUTH.json", "config.toml", "secrets/keep.log",
        ))
        for path in protected:
            write(path, 100, age_days=60)
        empty_memory = root / "memories-empty"
        empty_memory.mkdir()
        write(root / "old.log", 30, age_days=60)
        write(root / "recent.log", 5, age_days=1)

        rule = RULE_MAP["cx_logs"]
        stats = engine.scan_rule(rule)
        self.assertEqual((stats["total"], stats["files"]), (35, 2))
        self.assertEqual(stats["buckets"][AGE_STEPS.index(30)], 30)
        preview = engine.preview(rule, 30)
        self.assertEqual((preview["count"], preview["size"]), (1, 30))
        self.assertEqual(self.clean("cx_logs", age=30)["freed"], 30)
        self.assertFalse((root / "old.log").exists())
        self.assertTrue((root / "recent.log").exists())
        for path in protected:
            self.assertEqual(path.read_bytes(), b"x" * 100)
        self.assertTrue(empty_memory.is_dir())

    def test_non_codex_file_age_preserves_protected_subtrees(self):
        root = Path(self.local, "Zed", "logs", "archive", "session")
        write(root / "SeCrEtS" / "keep.log", 50, age_days=60)
        write(root / "SETTINGS.JSON", 60, age_days=60)
        (root / "credentials").mkdir()
        write(root / "old.log", 20, age_days=60)
        rule = RULE_MAP["zed_logs"]
        self.assertEqual(engine.scan_rule(rule)["buckets"][0], 20)
        self.assertEqual(engine.preview(rule, 0)["size"], 20)
        self.assertEqual(self.clean("zed_logs")["freed"], 20)
        self.assertTrue((root / "SeCrEtS" / "keep.log").is_file())
        self.assertTrue((root / "SETTINGS.JSON").is_file())
        self.assertTrue((root / "credentials").is_dir())
        self.assertFalse((root / "old.log").exists())

    def test_single_unit_top_ten(self):
        # files、whole（整项清理及按文件年龄清理）都应给出相对路径明细。
        for rule_id, directory, ext in (
            ("cx_sessions", "sessions", "jsonl"),
            ("cx_tmp", "tmp/project", "bin"),
            ("cx_logs", "log", "log"),
        ):
            with self.subTest(rule=rule_id):
                root = self.h(".codex", directory)
                for i in range(1, 13):
                    write(os.path.join(root, "sub", f"{i}.{ext}"), i, age_days=60)
                if rule_id == "cx_sessions":
                    write(os.path.join(root, "unrelated.bin"), 999)
                stats = engine.scan_rule(RULE_MAP[rule_id])
                self.assertEqual((stats["total"], stats["files"]), (78, 12))
                self.assertEqual([(x["name"], x["size"]) for x in stats["top"]],
                                 [(os.path.join("sub", f"{i}.{ext}"), i) for i in range(12, 2, -1)])

    def test_preview_counts_blocks_and_does_not_modify_files(self):
        # 备份通常是文件；同名规则若命中 home 下一级目录，最后的安全检查应拦截。
        write(self.h(".claude.json.backup-blocked", "keep"), 500)
        write(self.h(".claude", "backups", "old", "a"), 40)
        write(self.h(".claude", "backups", "old", "b"), 60)
        write(self.h(".codex", "sessions", "a.jsonl"), 30, age_days=60)
        write(self.h(".codex", "sessions", "b.jsonl"), 20, age_days=60)
        write(self.h(".codex", "sessions", "c.jsonl"), 90, age_days=1)

        before = self.snapshot()
        backup = engine.preview(RULE_MAP["cc_backups"], 0)
        self.assertEqual((backup["count"], backup["size"], backup["blocked"]), (1, 100, 1))
        self.assertEqual(backup["samples"], [{"path": os.path.join("~", ".claude", "backups", "old"),
                                              "size": 100}])
        batch = engine.preview_many([{"id": "cc_backups", "age": 0},
                                     {"id": "cx_sessions", "age": 30}], limit=1)
        self.assertEqual((batch["count"], batch["size"], batch["blocked"]), (3, 150, 1))
        self.assertEqual(batch["items"][0], backup)
        self.assertEqual(batch["items"][1]["samples"],
                         [{"path": os.path.join("~", ".codex", "sessions", "a.jsonl"), "size": 30}])
        self.assertEqual(self.snapshot(), before)

    def test_contents_exclude_case(self):
        # gm_tmp 没有 pattern 限制，只有大小写无关的 exclude 能保留 BiN。
        write(self.h(".gemini", "tmp", "BiN", "tool"), 40)
        write(self.h(".gemini", "tmp", "project", "chat"), 90)
        stats = engine.scan_rule(RULE_MAP["gm_tmp"])
        self.assertEqual((stats["total"], stats["buckets"][0]), (130, 90))
        self.assertEqual(self.clean("gm_tmp", age=0)["freed"], 90)
        self.assertTrue(os.path.isfile(self.h(".gemini", "tmp", "BiN", "tool")))

    def test_keep_priority_rules_never_cleaned(self):
        from aicleaner.cleaner import Cleaner
        write(self.h(".codex", "auth.json"), 10)
        report = Cleaner().run([{"id": "codex__rest", "age": 0}], "delete")
        self.assertEqual(report, [])
        self.assertTrue(os.path.exists(self.h(".codex", "auth.json")))

    def test_rest_not_double_counted(self):
        write(self.h(".codex", "log", "codex-tui.log"), 300, age_days=10)
        write(self.h(".codex", "state_5.sqlite"), 5000)
        write(self.h(".gemini", "tmp", "abc", "chat.json"), 200, age_days=40)
        write(self.h(".gemini", "antigravity", "conversations", "c1.pb"), 800, age_days=90)
        write(self.h(".gemini", "settings.json"), 7)
        res = scanner.Scanner().scan()
        by_id = {i["id"]: i for i in res["items"]}
        self.assertEqual(by_id["cx_logs"]["total"], 300)
        self.assertEqual(by_id["codex__rest"]["total"], 5000)
        self.assertEqual(by_id["gm_tmp"]["total"], 200)
        self.assertEqual(by_id["ag_conversations"]["total"], 800)
        self.assertEqual(by_id["gemini__rest"]["total"], 7)
        self.assertEqual(sum(i["total"] for i in res["items"]), 300 + 5000 + 200 + 800 + 7)

    @patch.object(scanner, "UNKNOWN_MIN_SIZE", 100)
    def test_unknown_ai_folder_detected(self):
        write(os.path.join(self.roaming, "SuperLLM Studio", "blob.bin"), 500)
        write(os.path.join(self.roaming, "Photoshop", "blob.bin"), 500)
        res = scanner.Scanner().scan()
        names = [i["name"] for i in res["items"] if i["priority"] == 5]
        self.assertEqual(names, ["SuperLLM Studio"])

    def test_trae_snapshots_keep_chat_databases_and_recent_entries(self):
        apps = ("Trae", "Trae CN", "TRAE SOLO", "TRAE SOLO CN")
        agents = [Path(self.roaming, app, "ModularData/ai-agent") for app in apps]
        for root in agents:
            write(root / "chat.db", 41, 90)
            write(root / "snapshot/old/data", 20, 15)
            write(root / "snapshot/current/data", 5, 13)
        items = {i["id"]: i for i in scanner.Scanner().scan(tools=["trae"])["items"]}
        self.assertEqual((items["trae__rest"]["priority"], items["trae__rest"]["total"]), (4, 4 * 41))
        self.assertEqual(items["trae_ai_snapshots"]["priority"], 2)
        self.assertEqual(self.clean("trae_ai_snapshots")["freed"], 4 * 20)
        for root in agents:
            self.assertFalse((root / "snapshot/old").exists())
            self.assertTrue((root / "snapshot/current/data").exists())
            self.assertEqual((root / "chat.db").read_bytes(), b"x" * 41)

    def test_dsh_only_obsolete_runtimes_and_old_attachments(self):
        base = Path(self.home, ".dsh")
        keep = ("dsh-runtimes/dsh-primary-runtime/bin/dsh", ".credentials.yaml", "profiles/a",
                "storages/b", "bot/c", "llm-deepseek/d")
        for name in keep:
            write(base / name, 13, 90)
        for name in ("dsh-primary-runtime.previous-1", "dsh-runtime-install-2"):
            write(base / "dsh-runtimes" / name / "bin/dsh", 10)
        write(base / "attachments/flat.txt", 3, 31)
        write(base / "attachments/s/old.txt", 7, 31)
        write(base / "attachments/s/new.txt", 9, 29)
        write(base / "cache/old", 5)
        write(base / "cache/.credentials.yaml", 31)
        write(base / "cache/settings.yaml", 41)
        items = {i["id"]: i for i in scanner.Scanner().scan(tools=["dsh"])["items"]}
        self.assertEqual((items["dsh__rest"]["priority"], items["dsh__rest"]["total"]), (4, 13 * len(keep)))
        self.assertEqual(self.clean("dsh_runtimes")["freed"], 20)
        self.assertEqual(self.clean("dsh_cache")["freed"], 5)
        self.assertEqual(self.clean("dsh_attachments")["freed"], 10)
        self.assertTrue((base / "attachments/s/new.txt").exists())
        for name in keep:
            self.assertEqual((base / name).read_bytes(), b"x" * 13)

    @patch.dict(os.environ, AICLEAN_FAKE_PLATFORM="macos")
    def test_kimi_cache_and_updates_are_disjoint_and_keep_identity(self):
        cache = Path(self.home, "Library/Caches")
        write(cache / "com.moonshot.kimichat/data", 7)
        write(cache / "com.moonshot.kimichat.ShipIt/archive", 11)
        write(cache / "kimi-desktop-updater/archive", 13)
        keep = (".kimi-code/bin/kimi", ".kimi-work/bin/kimi", ".kimi-webbridge/identity.json",
                ".kimi-code/config.toml", ".kimi-code/session_index.jsonl", ".kimi/cache/identity.json",
                ".kimi-webbridge/logs/daemon.pid", ".kimi-webbridge/logs/daemon.addr")
        for name in keep:
            write(self.h(name), 17, 90)
        write(self.h(".kimi-webbridge/logs/old.log"), 19, 8)
        self.assertEqual(self.clean("kimi_cache")["freed"], 7)
        self.assertEqual(self.clean("kimi_updates")["freed"], 24)
        self.assertEqual(self.clean("kimi_logs")["freed"], 19)
        for name in keep:
            self.assertEqual(Path(self.h(name)).read_bytes(), b"x" * 17)

    @patch.object(scanner, "UNKNOWN_MIN_SIZE", 1)
    def test_workbuddy_task_output_is_never_scanned(self):
        output = Path(self.home, "WorkBuddy")
        write(output / "task/report.md", 17)
        with patch.object(fsutil, "walk", wraps=fsutil.walk) as walk:
            result = scanner.Scanner().scan()
        self.assertNotIn(output, [Path(c.args[0]) for c in walk.call_args_list])
        self.assertNotIn(str(output), [p for i in result["items"] for p in i["paths"]])
        for folder in ("~/WorkBuddy", output / "task"):
            with self.assertRaises(ValueError):
                artifacts.validate_root(folder)

    def test_workbuddy_preserves_protected_subtrees(self):
        keep = (".workbuddy/cache/.mcp.json", ".workbuddy/cache/skills/tool", ".workbuddy/tmp/a/skills/tool",
                ".workbuddy-ai/logs/extensions/addon", ".codebuddy/sessions/b/Data/Public/auth/key",
                ".codebuddy/cache/c/settings.json", ".workbuddy/Data/Public/auth/key", ".workbuddy/.mcp.json",
                ".workbuddy/settings.json", ".workbuddy/skills/skill", ".workbuddy/extensions/addon",
                "AppData/Roaming/WorkBuddy/Data/Public/auth/session")
        for name in keep:
            write(self.h(name), 17, 90)
        write(self.h(".workbuddy/state.db"), 23)
        for name in (".workbuddy/cache/old", ".workbuddy/tmp/old", ".workbuddy-ai/logs/old",
                     ".codebuddy/sessions/old/chat.json"):
            write(self.h(name), 11, 90)
        rest = scanner.Scanner().scan(tools=["workbuddy"], priorities=[4])
        self.assertEqual([(i["id"], i["total"]) for i in rest["items"]], [("workbuddy__rest", 23)])
        for rid in ("wb_cache", "wb_temp", "wb_logs", "wb_sessions"):
            with self.subTest(rule=rid):
                self.assertEqual(engine.preview(RULE_MAP[rid], 0)["size"], 11)
                self.assertEqual(self.clean(rid)["freed"], 11)
        for name in keep:
            self.assertEqual(Path(self.h(name)).read_bytes(), b"x" * 17)

    def test_workbuddy_incomplete_tree_is_not_cleanable(self):
        root = Path(self.home, ".workbuddy/tmp/task")
        write(root / "old.log", 11, 90)
        write(root / "hidden/settings.json", 17, 90)
        scandir = os.scandir

        def guarded(path):
            if Path(path) == root / "hidden":
                raise PermissionError("denied")
            return scandir(path)

        with patch.object(os, "scandir", guarded):
            self.assertEqual(engine.preview(RULE_MAP["wb_temp"], 0)["count"], 0)
            self.assertEqual(self.clean("wb_temp", age=0, mode="recycle")["removed"], 0)
        self.assertTrue((root / "old.log").is_file())
        self.assertTrue((root / "hidden/settings.json").is_file())

    def test_new_sessions_keep_memory_and_recent_turns(self):
        for rid, folder in (("dsh_sessions", ".dsh/sessions/project"),
                            ("kimi_sessions", ".kimi-code/sessions/project"),
                            ("wb_sessions", ".workbuddy-ai/sessions"),
                            ("dbw_sessions", ".doubao-work/sessions")):
            with self.subTest(rule=rid):
                root = Path(self.home, folder)
                keep = [root / "Memory/keep", root / "saved/memory/note"]
                if rid == "dsh_sessions":
                    keep.extend((root / "locked/session.lock", root.parent / "memory/note"))
                if rid == "kimi_sessions":
                    keep.append(root / "session_index.jsonl")
                for path in keep:
                    write(path, 31, 90)
                write(root / "old/messages.jsonl", 17, 31)
                write(root / "new/messages.jsonl", 13, 29)
                self.assertEqual(RULE_MAP[rid].priority, 3)
                self.assertEqual(self.clean(rid)["freed"], 17)
                self.assertFalse((root / "old").exists())
                self.assertTrue((root / "new/messages.jsonl").exists())
                for path in keep:
                    self.assertTrue(path.exists(), path)

    def test_doubao_cache_logs_and_temp_age(self):
        write(Path(self.roaming, "豆包Work/Cache/data"), 7)
        write(self.h(".doubao/tmp/old"), 11, 8)
        write(self.h(".doubao/tmp/new"), 13, 6)
        logs = Path(self.home, ".doubaowork/logs/archive")
        write(logs / "old.log", 17, 8)
        write(logs / "new.log", 19, 6)
        self.assertEqual(self.clean("dbw_cache")["freed"], 7)
        self.assertEqual(self.clean("dbw_temp")["freed"], 11)
        self.assertEqual(self.clean("dbw_logs")["freed"], 17)
        self.assertTrue((logs / "new.log").exists())

    def test_new_windows_crash_dumps(self):
        dumps = Path(self.local, "CrashDumps")
        for name in ("DSH", "DeepSeek", "Kimi", "WorkBuddy", "CodeBuddy", "Doubao", "豆包", "Other"):
            write(dumps / (name + ".exe.123.dmp"), 11)
        self.assertEqual(self.clean("crash_dumps")["freed"], 7 * 11)
        self.assertEqual(os.listdir(dumps), ["Other.exe.123.dmp"])


class TestPlatforms(FakeHome):
    def platform_env(self, platform):
        return patch.dict(os.environ, AICLEAN_FAKE_PLATFORM=platform,
                          AICLEAN_FAKE_ROOT=os.path.join(self.root, platform))

    def test_no_overlapping_rules(self):
        """任意两条规则覆盖的路径不能互相包含，否则会重复统计。"""
        for platform in ("windows", "macos", "linux"):
            with self.subTest(platform=platform), self.platform_env(platform):
                for rule in RULES:
                    for pattern in rule.paths:
                        sample = pattern.replace("*", "x").replace("[Cc]", "C")
                        root = paths.expand_one(sample)
                        self.assertTrue(paths.is_within(root, self.root), root)
                        if rule.mode == "whole":
                            write(root, 1)
                        elif rule.mode == "old_versions":
                            # 版本规则只覆盖实际能解析的版本子项。
                            write(os.path.join(root, "pkg-1.0.0"), 1)
                        else:
                            os.makedirs(root, exist_ok=True)

                owners = {}
                for rule in RULES:
                    _, covered = engine.units(rule)
                    self.assertTrue(covered, f"{rule.id} 未命中任何夹具")
                    for path in covered:
                        key = Path(paths.norm_key(path))
                        self.assertEqual(owners.setdefault(key, rule.id), rule.id, str(key))
                for path, owner in owners.items():
                    for parent in path.parents:
                        if parent in owners:
                            self.assertEqual(owner, owners[parent], f"{path} 与 {parent} 重叠")

    def test_tool_and_package_paths(self):
        # 用各平台的真实布局拼出夹具，避免用被测函数本身生成期望结果。
        for platform, support, zed, cache in (
            ("windows", "AppData/Roaming", "AppData/Local/Zed/cache", "AppData/Local"),
            ("macos", "Library/Application Support", "Library/Caches/Zed", "Library/Caches"),
            ("linux", ".config", ".cache/zed", ".cache"),
        ):
            with self.subTest(platform=platform), self.platform_env(platform):
                home = Path(self.root, platform, "home")
                samples = {
                    "lm_cache": [f"{support}/LM Studio/Code Cache/a"],
                    "lm_models": [".lmstudio/models/a", ".cache/lm-studio/models/b"],
                    "lm_logs": [".cache/lm-studio/server-logs/a.log"],
                    "zed_cache": [f"{zed}/a"],
                    "cherry_studio_cache": [f"{support}/Cherry Studio/GPUCache/a"],
                    "chatbox_cache": [f"{support}/chatbox/Cache/a"],
                    "traesolo_cache": [f"{support}/TRAE SOLO/Cache/a"],
                    "traesolocn_cache": [f"{support}/TRAE SOLO CN/CachedData/a"],
                    "dsh_cache": [f"{support}/DeepSeek Harness/GPUCache/a"],
                    "kimi_cache": [f"{support}/kimi-desktop/Code Cache/a"],
                    "wb_cache": [f"{support}/CodeBuddyExtension/Cache/a"],
                    "dbw_cache": [f"{support}/{app}/Cache/a" for app in ("豆包", "豆包Work", "Doubao Work")],
                    "cx_shell": [".codex/shell_snapshots/a.sh"],
                    "cx_turn_diff": [".codex/turn-diff-snapshots/turn/a"],
                    "inference_cache": [".triton/cache/a", ".cache/vllm/b", ".cache/mlx/c"],
                    "npx": [".npm/_npx/a"],
                    "npm_cache": [".npm/_cacache/a"],
                    "playwright": [f"{cache}/ms-playwright/chromium-1140/browser"],
                }
                if platform == "windows":
                    samples["trae_sys_cache"] = ["AppData/Local/TRAE SOLO CN/Cache/b"]
                    samples["dbw_cache"].append("AppData/Local/DoubaoWork/GPUCache/b")
                elif platform == "macos":
                    samples["trae_sys_cache"] = ["Library/Caches/com.trae.solo.cn/b"]
                    samples["dbw_cache"].extend(["Library/Caches/com.doubao.app/b",
                                                 "Library/Caches/com.bytedance.doubao.mac/c"])
                for pkg in ("uv", "pip", "pnpm"):
                    directory = {"uv": "uv/cache", "pip": "pip/cache", "pnpm": "pnpm-cache"}
                    folder = directory[pkg] if platform == "windows" else pkg
                    samples[f"{pkg}_cache"] = [f"{cache}/{folder}/a"]
                for names in samples.values():
                    for name in names:
                        write(home / name, 13, age_days=60)
                result = scanner.Scanner().scan()
                self.assertEqual(result["disk"]["platform"], platform)
                self.assertEqual({i["id"]: i["total"] for i in result["items"]},
                                 {key: len(names) * 13 for key, names in samples.items()})


class TestFilesystem(FakeHome):
    def test_skip_paths_prunes_only_matching_entries(self):
        skip = self.h("a", "cache")
        file = self.h("a", "b", "ignore")
        keep = self.h("a", "cache2", "keep")
        other = self.h("other", "cache", "data")
        write(os.path.join(skip, "nested", "ignored"), 100)
        write(file, 100)
        write(keep, 9)
        write(other, 11)
        keys = {paths.norm_key(p) for p in (skip, file)}
        index = fsutil.SkipPaths(keys)
        for excluded in (keys, index):
            seen, dirs = [], []
            size, count, _ = fsutil.walk(self.home, lambda p, s, m, d: seen.append((p, d)),
                                         skip=excluded, on_dir=dirs.append)
            self.assertEqual((size, count), (20, 2))
            self.assertCountEqual(seen, [(keep, 3), (other, 3)])
            self.assertNotIn(skip, dirs)
        self.assertEqual(fsutil.walk(self.h("a"), skip=index)[:2], (9, 1))

    def test_recycle_collision_and_trashinfo(self):
        for platform in ("macos", "windows", "linux"):
            root = Path(self.root, platform)
            with self.subTest(platform=platform), patch.dict(
                os.environ, AICLEAN_FAKE_PLATFORM=platform, AICLEAN_FAKE_ROOT=str(root)
            ):
                source = root / "home/.claude/cache/缓存 #1.bin"
                for size in (10, 20):
                    write(source, size)
                    report = self.clean("cc_cache", mode="recycle")
                    self.assertEqual((report["freed"], report["failed"]), (size, 0))
                    self.assertFalse(source.exists())
                trash = root / "Trash"
                files = trash / "files" if platform == "linux" else trash
                self.assertEqual((files / source.name).read_bytes(), b"x" * 10)
                self.assertCountEqual([p.stat().st_size for p in files.iterdir()], [10, 20])
                if platform == "linux":
                    records = list((trash / "info").iterdir())
                    self.assertCountEqual([p.name for p in records],
                                          [p.name + ".trashinfo" for p in files.iterdir()])
                    for record in records:
                        title, path, date = record.read_text(encoding="utf-8").splitlines()
                        self.assertEqual(title, "[Trash Info]")
                        self.assertEqual(path, "Path=" + quote_from_bytes(os.fsencode(source)))
                        self.assertRegex(date, r"^DeletionDate=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")

    @patch.dict(os.environ, AICLEAN_FAKE_PLATFORM="linux")
    def test_failed_recycle_rolls_back_only_new_metadata_and_never_deletes(self):
        source = Path(self.h(".claude", "cache", "data"))
        write(source, 25)
        info = Path(self.root, "Trash", "info")
        write(info / "data.trashinfo", 5)
        with patch.object(fsutil, "_rename_exclusive", side_effect=PermissionError("busy")) as move:
            report = self.clean("cc_cache", mode="recycle")
        move.assert_called_once()
        self.assertEqual((report["failed"], report["removed"], report["freed"]), (1, 0, 0))
        self.assertEqual(source.read_bytes(), b"x" * 25)
        self.assertEqual(list(info.iterdir()), [info / "data.trashinfo"])
        self.assertEqual((info / "data.trashinfo").read_bytes(), b"x" * 5)

    def test_windows_partial_batch_retries_remaining_items_only(self):
        items = [(self.h("cache", name), size) for name, size in (("a", 10), ("b", 20), ("c", 30))]
        for path, size in items:
            write(path, size)

        def fake_shell(chunk):
            # 批次仅成功移动 a；逐项重试时 b 成功、c 仍被占用。
            path, _ = chunk[0]
            if path != items[2][0]:
                os.rename(path, path + ".trashed")
            return 0 if chunk == [items[1]] else 1

        result = fsutil.Result()
        with patch.object(fsutil, "_shell_delete", side_effect=fake_shell) as shell:
            fsutil._recycle_windows(items, result, batch=3)
        self.assertEqual(shell.call_args_list, [call(items), call([items[1]]), call([items[2]])])
        self.assertEqual((result.removed, result.freed, result.failed), (2, 30, 1))
        self.assertEqual(Path(items[2][0]).read_bytes(), b"x" * 30)


class TestRunningProcesses(unittest.TestCase):
    @patch.object(scanner.subprocess, "run")
    def test_parses_tasklist_and_ps(self, run):
        for platform, output, expected in (
            ("windows", '"Cursor.EXE","20","Console","1","1,240 K"\r\n"Foo, Bar.exe","9"\r\n',
             {"cursor", "foo, bar"}),
            ("macos", "/Applications/Visual Studio Code.app/Contents/MacOS/Electron\n/usr/bin/zed\n",
             {"visual studio code", "electron", "zed"}),
            ("linux", "  /usr/local/bin/vllm\nzed-editor\n\n", {"vllm", "zed-editor"}),
        ):
            windows = platform == "windows"
            run.return_value.stdout = output
            with self.subTest(platform=platform), patch.object(scanner.os, "name", "nt" if windows else "posix"):
                names = scanner.running_processes()
                cmd = ["tasklist", "/fo", "csv", "/nh"] if windows else ["ps", "-A", "-o", "comm="]
                self.assertEqual(run.call_args.args[0], cmd)
                self.assertEqual(names, expected | {name + ".exe" for name in expected})


class TestVersionParse(unittest.TestCase):
    def test_stable_and_prerelease_sort_keys(self):
        stable = engine.parse_version("app-2.1.10", sort_key=True)
        for suffix in ("-rc.1", "-alpha2", "-BETA", "-preview"):
            name = "app-2.1.10" + suffix
            with self.subTest(name=name):
                self.assertEqual(engine.parse_version(name), ("app", (2, 1, 10)))
                self.assertEqual(engine.parse_version(name, sort_key=False), engine.parse_version(name))
                self.assertGreater(stable, engine.parse_version(name, sort_key=True))
        self.assertLess(stable, engine.parse_version("app-2.1.11-rc.1", sort_key=True))

    def test_parse(self):
        from aicleaner.engine import parse_version
        self.assertEqual(parse_version("2.1.304"), ("", (2, 1, 304)))
        self.assertEqual(parse_version("github.copilot-chat-0.30.3"), ("github.copilot-chat", (0, 30, 3)))
        self.assertEqual(parse_version("chromium-1140"), ("chromium", (1140,)))
        self.assertEqual(parse_version("chromium_headless_shell-1140")[0], "chromium_headless_shell")
        self.assertEqual(parse_version("devsense.composer-php-vscode-1.70.18851-universal"),
                         ("devsense.composer-php-vscode", (1, 70, 18851)))
        self.assertEqual(parse_version("app-0.9.1"), ("app", (0, 9, 1)))
        self.assertIsNone(parse_version("extensions.json"))
        self.assertIsNone(parse_version("claudevm.bundle"))


if __name__ == "__main__":
    unittest.main()
