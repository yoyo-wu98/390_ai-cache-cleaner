"""在临时 home 下验证定向扫描、Agent CLI 和真实 MCP stdio 子进程。"""
import json
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fixtures_cleaner import PROJECT, FakeHome, write
from aicleaner import agent, engine, scanner
from aicleaner.rules import AGE_STEPS, RULE_MAP, RULES


class AgentHome(FakeHome):
    def setUp(self):
        super().setUp()
        self.cache = Path(self.h(".claude/cache/blob"))
        self.log = Path(self.h(".codex/log/旧.log"))
        self.session = Path(self.h(".codex/sessions/old.jsonl"))
        self.auth = Path(self.h(".codex/auth.json"))
        for path, size in [(self.cache, 4096), (self.log, 2048), (self.session, 1024), (self.auth, 512),
                           (self.h(".codex/archived_sessions/old.jsonl"), 256)]:
            write(path, size, age_days=60)
        write(self.h(".codex/sessions/new.jsonl"), 32, age_days=9)

    def cli(self, *args, code=0, stdin=b"", running=False):
        env = dict(os.environ, HOME=self.home, USERPROFILE=self.home, PATH=self.root,
                   PYTHONNOUSERSITE="1", PYTHONWARNINGS="default", PYTHONIOENCODING="utf-8")
        cmd = [sys.executable, "-B"]
        if running:
            # 只在被测子进程中固定进程列表；不依赖宿主机进程名或新增生产环境开关。
            cmd.extend(["-c", f"import sys; sys.path.insert(0, {str(PROJECT)!r}); "
                        "from aicleaner import scanner; scanner.running_processes=lambda:{'codex.exe'}; "
                        "import app; sys.exit(app.main())"])
        else:
            cmd.append(str(PROJECT / "app.py"))
        r = subprocess.run([*cmd, *args], input=stdin, cwd=self.root, env=env, capture_output=True, timeout=15)
        self.assertEqual(r.returncode, code, (args, r.stderr, r.stdout[:500]))
        if code == 2:
            self.assertTrue(r.stderr)
            self.assertEqual(r.stdout, b"")
        else:
            self.assertEqual(r.stderr, b"")
        return r.stdout.decode("utf-8")

    def output(self, *args, **kwargs):
        return json.loads(self.cli(*args, "--format", "agent", **kwargs))


class TestScopedScan(AgentHome):
    def test_only_selected_rules_and_roots(self):
        s = scanner.Scanner()
        with patch.object(engine, "scan_rule", wraps=engine.scan_rule) as run, \
                patch.object(s, "_scan_rest", wraps=s._scan_rest) as rest, \
                patch.object(s, "_scan_unknown", wraps=s._scan_unknown) as unknown:
            result = s.scan(tools=["codex"], priorities=[1, 2])
            self.assertEqual({c.args[0].id for c in run.call_args_list},
                             {r.id for r in RULES if r.tool == "codex" and r.priority <= 2})
            self.assertEqual({i["id"] for i in result["items"]}, {"cx_logs", "cx_archived"})
            rest.assert_not_called()
            unknown.assert_not_called()
            run.reset_mock()
            keep = s.scan(tools=["codex"], priorities=[4])
            run.assert_not_called()
            self.assertEqual([(i["id"], i["total"]) for i in keep["items"]], [("codex__rest", 512)])
            rest.assert_called_once_with({"codex"})
            unknown.assert_not_called()
            self.assertEqual(s.status()["total"], s.status()["done"])

    def test_fast_unknown_and_empty_selection(self):
        with open(self.h("BigLLMCache"), "wb") as file:
            file.truncate(25 * 1024 * 1024)
        s = scanner.Scanner()
        with patch.object(s, "_scan_unknown", wraps=s._scan_unknown) as unknown:
            self.assertFalse(s.scan(priorities=[5], include_unknown=False)["items"])
            self.assertFalse(s.scan(tools=[])["items"])
            self.assertFalse(s.scan(ids=[])["items"])
            unknown.assert_not_called()
            self.assertEqual(s.scan(tools=["unknown"])["items"][0]["priority"], 5)
            unknown.assert_called_once()
        found = self.output("--priority", "5")
        self.assertEqual(found["recommended_actions"][0]["id"], "review_unknown")
        self.assertFalse(self.output("--priority", "5", "--fast")["items"])

    def test_partial_rescan_keeps_other_items_and_coverage(self):
        s = scanner.Scanner()
        s.scan()
        before = s.items.copy()
        covered = s.covered.copy()
        self.log.unlink()
        with patch.object(s, "_scan_rest") as rest, patch.object(s, "_scan_unknown") as unknown:
            s.scan(["cx_logs"])
            rest.assert_not_called()
            unknown.assert_not_called()
        before.pop("cx_logs")
        self.assertEqual(s.items, before)
        for rid in before.keys() & covered.keys():
            self.assertIs(s.covered[rid], covered[rid])
        self.assertNotIn("cc_cache", {i["id"] for i in s.scan(tools=["codex"])["items"]})

    def test_nested_tool_root_is_not_rest(self):
        write(self.h(".gemini/antigravity/conversations/c1.pb"), 800)
        write(self.h(".gemini/settings.json"), 7)
        data = scanner.Scanner().scan(tools=["gemini"])
        self.assertEqual([(i["id"], i["total"]) for i in data["items"]], [("gemini__rest", 7)])


class TestAgentCLI(AgentHome):
    def test_manifest(self):
        raw = self.cli("--describe")
        self.assertLess(len(raw.encode()), 4096)
        manifest = json.loads(raw)
        self.assertEqual(manifest["name"], "Prune")
        self.assertEqual(manifest["schema_version"], "1.0")
        self.assertEqual(set(manifest["exit_codes"]), set("0123"))
        self.assertEqual(len(manifest["workflow"]), 3)
        self.assertFalse(manifest["priorities"]["4"]["cleanable"])
        self.assertIn("codex", {t["key"] for t in manifest["tools"]})
        self.assertIn("--mcp", manifest["mcp"]["args"])
        self.assertIn("--ai-backends", manifest["commands"]["ai_backends"])
        self.assertIn("detect_ai_reviewers", manifest["sessions"]["mcp"])

    def test_agent_sizes_limits_age_and_recommendations(self):
        before = self.snapshot()
        e = self.output("--json", "--tool", "codex", "--min-size", "1KB", "--limit", "1", running=True)
        s = e["summary"]
        self.assertEqual((e["action"], e["schema_version"]), ("scan", "1.0"))
        self.assertEqual((s["matched_items"], s["returned_items"], s["omitted_items"]), (4, 1, 3))
        self.assertEqual(s["omitted_bytes"], 1056 + 512 + 256)
        self.assertEqual(set(s["by_priority"]), set("12345"))
        self.assertEqual(s["by_priority"]["3"]["cleanable_bytes"], 1024)
        self.assertEqual(s["by_priority"]["4"]["cleanable_bytes"], 0)
        self.assertEqual(s["running_tools"][0]["affected_items"], 4)
        self.assertIn("used_pct", s["disk"])
        item, = e["items"]
        self.assertTrue(item["running"])
        self.assertEqual((item["id"], item["age_options"]["30d"]), ("cx_logs", "2.0 KB"))
        self.assertIn("all", item["age_options"])
        self.assertTrue(item["paths"][0].startswith("~/"))
        self.assertIn("运行中", e["presentation"]["markdown"])
        self.assertIn("cx_logs", e["presentation"]["ascii_bars"])
        self.assertEqual({a["id"] for a in e["recommended_actions"]},
                         {"clean_safe", "inspect_cx_sessions", "close_running_apps"})
        self.assertEqual(self.snapshot(), before)

    def test_markdown_actions_stay_in_scope(self):
        md = self.cli("--format", "agent-md", "--tool", "codex", "--json", running=True)
        self.assertEqual(md.splitlines()[0], "# Prune · AI 空间扫描报告")
        for label in ("优先级", "建议清理", "运行中", "--save-plan", "--inspect", "推荐下一步"):
            self.assertIn(label, md)
        self.assertNotIn("cc_cache", md)
        e = self.output("--rule", "cx_logs:45", "--rule", "cx_archived", "--limit", "0")
        action = next(a for a in e["recommended_actions"] if a["id"] == "clean_safe_and_advised")
        self.assertTrue(action["requires_confirmation"])
        self.assertEqual(action["preview_mcp"]["arguments"]["rules"], ["cx_logs:45", "cx_archived:30"])
        self.assertIn("--rule cx_logs:45", action["plan_command"])

    def test_verbose_and_legacy_json(self):
        for i in range(12):
            write(self.h(".codex/cache", str(i)), i + 1)
        for i in range(3):
            write(self.h(".codex", f"{i}.log"), 256)
        compact = {i["id"]: i for i in self.output("--tool", "codex")["items"]}
        verbose = {i["id"]: i for i in self.output("--tool", "codex", "--verbose")["items"]}
        self.assertEqual(len(compact["cx_cache"]["top"]), 3)
        self.assertEqual(len(verbose["cx_cache"]["top"]), 10)
        self.assertNotIn("paths", compact["cx_logs"])
        self.assertEqual(len(verbose["cx_logs"]["paths"]), 4)
        raw = json.loads(self.cli("--format", "json", "--rule", "cx_logs"))
        self.assertEqual(raw["items"][0]["total"], 2048 + 3 * 256)
        self.assertIn("buckets", raw["items"][0])

    def test_inspect_age_and_exact_preview(self):
        with patch.object(engine, "scan_rule", wraps=engine.scan_rule) as scan:
            data = agent.inspect_rule("cx_sessions", 10)
            scan.assert_called_once_with(RULE_MAP["cx_sessions"])
        self.assertEqual(data, self.output("--inspect", "cx_sessions", "--age", "10"))
        self.assertEqual([b["days"] for b in data["age_breakdown"]], AGE_STEPS)
        self.assertEqual(data["rule"]["selected_age_days"], 10)
        self.assertEqual(data["stats"]["files"], 2)
        self.assertEqual(data["preview"]["count"], 1)
        self.assertEqual(data["preview"]["size"], 1024)
        self.assertTrue(data["preview"]["samples"][0]["path"].endswith("old.jsonl"))
        self.assertIn("cx_sessions:10", data["next_actions"][0]["plan_command"])
        self.assertEqual(self.output("--rule", "cx_sessions:10")["items"][0]["cleanable_bytes"], 1024)

    def test_rule_priority_and_exclusion_combinations(self):
        args = ["--priority", "1", "--priority", "3", "--exclude-tool", "claude_code",
                "--rule", "cc_cache", "--rule", "cx_logs", "--rule", "cx_sessions:10",
                "--rule", "cx_archived", "--exclude-rule", "cx_logs"]
        self.assertEqual([i["id"] for i in self.output(*args)["items"]], ["cx_sessions"])
        dry = self.output("--clean", "--age", "0", *args)
        self.assertEqual(dry["summary"]["target_count"], 1)
        self.assertEqual(dry["items"][0]["age"], 10)
        self.assertFalse(Path(self.root, "plans").exists())
        raw = json.loads(self.cli("--clean", "--min-size", "4096", "--json"))
        self.assertEqual([i["id"] for i in raw["items"]], ["cc_cache"])
        self.assertEqual([agent.parse_size(x) for x in ("500KB", "10MB", "1GB", "500")],
                         [512000, 10485760, 1073741824, 500])

    def test_preview_limit_does_not_change_plan_or_execution_scope(self):
        plan = self.output("--clean", "--rule", "cc_cache", "--rule", "cx_logs",
                           "--limit", "1", "--save-plan")
        self.assertEqual(len(plan["items"]), 1)
        self.assertEqual(plan["summary"]["target_count"], 2)
        self.assertEqual(plan["summary"]["omitted_items"], 1)
        self.assertIn("cx_logs", plan["presentation"]["markdown"])
        self.assertIn("cc_cache", plan["presentation"]["markdown"])
        self.assertIn("--fake-root", plan["apply_command"])
        self.assertTrue(self.log.exists() and self.cache.exists())

    def test_unlimited_markdown_and_size_threshold(self):
        self.assertEqual(agent.parse_size("1.5MB"), 1572864)
        self.assertEqual(self.output("--min-size", "1.5KB", "--limit", "0")["summary"]["returned_items"], 2)
        md = self.cli("--format", "agent-md", "--limit", "0", "--verbose")
        self.assertIn("old.jsonl", md)
        self.assertIn("## 3 谨慎清理", md)

    def test_invalid_args_have_no_stdout_or_side_effects(self):
        before = self.snapshot()
        for args in ("--save-plan", "--clean --yes --save-plan", "--apply xxx", "--allow-running",
                     "--apply pln_12345678 --confirm t --mode delete", "--clean --rule codex__rest",
                     "--inspect missing", "--rule cx_logs:-1", "--clean --priority 1 --priority 5",
                     "--limit -1", "--min-size -10", "--exclude-rule bogus", "--tool missing",
                     "--report --mcp", "--clean --yes --limit 3", "--clean --save-plan --limit -1",
                     "--sessions --ai-backends", "--sessions --ai-provider none", "--ai-model model",
                     "--ai-backends --ai-base-url http://localhost", "--sessions --ai-consent-send",
                     "--sessions --review --ai-provider invalid", "--sessions --review --ai-api-key rejected",
                     "--version", "--help", "--clean --rule cx_logs:1 --rule cx_logs:2"):
            with self.subTest(args=args):
                self.cli("--format", "agent", *args.split(), code=2)
        self.assertEqual(self.snapshot(), before)


class TestPlan(AgentHome):
    def plan(self, *args, **kwargs):
        return self.output("--clean", "--rule", "cx_logs:30", "--save-plan", *args, **kwargs)

    def apply(self, plan, *args, **kwargs):
        return self.output("--apply", plan["plan_id"], "--confirm", plan["confirm_token"], *args, **kwargs)

    def file(self, plan):
        return Path(self.root, "plans", plan["plan_id"] + ".json")

    def test_recycle_bad_token_replay_and_path_traversal(self):
        plan = self.plan()
        self.assertRegex(plan["confirm_token"], "^[0-9a-f]{16}$")
        self.assertTrue(plan["dry_run"])
        self.assertIn(plan["confirm_token"], plan["apply_command"])
        self.assertEqual(plan["summary"]["size_bytes"], 2048)
        self.assertTrue(plan["items"][0]["samples"])
        path = self.file(plan)
        if os.name == "posix":
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        body = path.read_text(encoding="utf-8")
        self.assertNotIn(plan["confirm_token"], body)
        self.assertNotIn("path", body)
        self.assertNotIn("samples", body)
        self.assertEqual(json.loads(body)["requests"], [{"id": "cx_logs", "age": 30}])
        for bad in (dict(plan, plan_id="../" + plan["plan_id"]), dict(plan, confirm_token="0" * 16),
                    dict(plan, plan_id="pln_99999999")):
            self.assertEqual(self.apply(bad, code=3)["status"], "invalid_plan")
        self.assertTrue(self.log.exists())
        receipt = self.apply(plan)
        self.assertEqual(receipt["status"], "ok")
        self.assertEqual((receipt["freed_bytes"], receipt["trashed_bytes"]), (0, 2048))
        self.assertIn("清空", receipt["trash_note"])
        self.assertEqual(Path(self.root, "Trash", self.log.name).stat().st_size, 2048)
        self.assertFalse(path.exists())
        self.apply(plan, code=3)
        self.assertTrue(self.auth.exists())

    def test_running_block_retry_force_delete(self):
        plan = self.plan("--mode", "delete", running=True)
        self.assertEqual(plan["summary"]["running_tools"][0]["tool"], "codex")
        blocked = self.apply(plan, running=True, code=3)
        self.assertEqual(blocked["status"], "blocked_running")
        self.assertIn("--allow-running", blocked["force_command"])
        self.assertTrue(self.file(plan).exists())
        self.assertTrue(self.log.exists())
        result = self.apply(plan, "--allow-running", running=True)
        self.assertEqual((result["freed_bytes"], result["trashed_bytes"]), (2048, 0))
        self.assertFalse(self.log.exists())
        self.assertFalse(Path(self.root, "Trash").exists())

    def test_expiry_and_auto_cleanup(self):
        plan = agent.create_plan([{"id": "cx_logs"}], ttl_sec=0)
        self.assertEqual(self.apply(plan, code=3)["status"], "expired")
        other = self.file(plan).parent / "notes.json"
        other.write_text('{"expires_at": 0}', encoding="utf-8")
        self.plan()
        self.assertFalse(self.file(plan).exists())
        self.assertTrue(other.is_file())
        self.assertTrue(self.log.exists())

    def test_tampering_and_changed_preview_blocked(self):
        plan = self.plan()
        path = self.file(plan)
        original = json.loads(path.read_bytes())
        for patch_data in ({"mode": "delete"}, {"requests": [{"id": "cx_sessions", "age": 0}]},
                           {"expires_at": original["expires_at"] + 60}, {"summary": []},
                           {"path": str(self.auth)}, {"token_hash": 1}):
            path.write_text(json.dumps({**original, **patch_data}), encoding="utf-8")
            self.apply(plan, code=3)
        path.write_text(json.dumps(original), encoding="utf-8")
        write(self.log.parent / "later.log", 8192, age_days=60)
        self.apply(plan, code=3)
        self.assertTrue(all(p.exists() for p in (self.log, self.session, self.auth)))

    @unittest.skipIf(os.name == "nt", "Windows 创建软链接需要权限")
    def test_plan_links_are_rejected(self):
        outside = Path(self.root, "other")
        outside.mkdir()
        directory = Path(self.root, "plans")
        directory.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            agent.create_plan([{"id": "cx_logs"}])
        self.assertFalse(list(outside.iterdir()))
        directory.unlink()
        plan = self.plan()
        link = self.file(plan)
        saved = link.rename(outside / "copy.json")
        link.symlink_to(saved)
        self.apply(plan, code=3)
        self.assertTrue(self.log.exists())
        self.assertTrue(saved.exists())

    def test_input_validation_and_cautious_dedup(self):
        for req in ([], [{"id": "unknown"}], [{"id": "cx_logs", "age": -1}],
                    [{"id": "cx_logs", "age": True}], [{"id": "cx_logs", "path": str(self.auth)}]):
            with self.assertRaises(ValueError):
                agent.create_plan(req)
        with self.assertRaises(ValueError):
            agent.create_plan([{"id": "cx_logs"}], mode="purge")
        with patch.object(RULE_MAP["cx_logs"], "priority", 4), self.assertRaises(ValueError):
            agent.create_plan([{"id": "cx_logs"}])
        plan = agent.create_plan([{"id": "cx_sessions"}] * 2)
        self.assertEqual(plan["summary"]["rule_count"], 1)
        self.assertTrue(plan["summary"]["has_cautious"])
        self.assertIn("谨慎", plan["presentation"]["markdown"])

    def test_one_concurrent_consumer(self):
        plan = self.plan()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: agent.apply_plan(plan["plan_id"], plan["confirm_token"]), range(2)))
        self.assertCountEqual([r["status"] for r in outcomes], ["ok", "invalid_plan"])
        self.assertEqual(list(self.file(plan).parent.iterdir()), [])

    def test_partial_does_not_fall_back_to_delete(self):
        plan = self.plan()
        Path(self.root, "Trash").write_bytes(b"not a directory")
        result = self.apply(plan, code=1)
        self.assertEqual((result["status"], result["failed"]), ("partial", 1))
        self.assertTrue(result["next_actions"])
        self.assertTrue(self.log.exists())
        self.assertFalse(self.file(plan).exists())


def rpc(rid, method, **params):
    msg = {"jsonrpc": "2.0", "method": method, "params": params}
    if rid is not None:
        msg["id"] = rid
    return msg


def call(rid, name, **args):
    return rpc(rid, "tools/call", name=name, arguments=args)


class TestMCP(AgentHome):
    def send(self, *messages, running=False):
        data = "".join(json.dumps(m) + "\n" for m in messages)
        raw = self.cli("--mcp", stdin=data.encode(), running=running)
        responses = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual([r["id"] for r in responses], [m["id"] for m in messages if "id" in m])
        for response in responses:
            self.assertEqual(response["jsonrpc"], "2.0")
            if "result" in response and "structuredContent" in response["result"]:
                result = response["result"]
                self.assertTrue(result["content"][0]["text"])
                self.assertEqual(json.loads(result["content"][1]["text"]), result["structuredContent"])
        return responses

    def test_stdio_all_tools_and_confirmed_apply(self):
        responses = self.send(
            rpc(0, "initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "tests"}),
            rpc(None, "notifications/initialized"), rpc(1, "ping"), rpc(2, "tools/list"),
            call(3, "scan_ai_caches", tools=["codex"], priorities=[1, 3], min_size="1KB",
                 exclude_rules=["cx_sessions"], limit=1, fast=True, verbose=True),
            call(4, "inspect_cache_rule", rule_id="cx_sessions", age_days=0, sample_limit=1),
            call(5, "check_running_ai_tools", tools=["codex"]),
            call(6, "plan_cache_clean", rules=[{"id": "cx_logs", "age": 30}, "cx_sessions:90"],
                 priorities=[1, 3], exclude_tools=["claude_code"]), running=True)
        init, ping, listing, scan, inspect, running, plan = [r["result"] for r in responses]
        self.assertEqual(init["protocolVersion"], "2025-06-18")
        self.assertEqual(init["capabilities"], {"tools": {}})
        self.assertEqual(init["serverInfo"], {"name": "prune", "version": "2.0.0"})
        self.assertEqual(ping, {})
        tools = listing["tools"]
        self.assertCountEqual([t["name"] for t in tools], [
            "scan_ai_caches", "inspect_cache_rule", "plan_cache_clean", "apply_cache_clean",
            "check_running_ai_tools", "scan_stale_artifacts", "plan_artifact_clean",
            "list_all_sessions", "detect_ai_reviewers", "review_session_transcripts", "plan_session_clean",
        ])
        for t in tools:
            self.assertEqual(t["annotations"]["destructiveHint"], t["name"] == "apply_cache_clean")
            self.assertEqual(t["annotations"]["readOnlyHint"], t["name"] != "apply_cache_clean")
            self.assertEqual(t["annotations"]["openWorldHint"], t["name"] == "review_session_transcripts")
            self.assertEqual(t["inputSchema"]["type"], "object")
        schemas = {t["name"]: t["inputSchema"]["properties"] for t in tools}
        self.assertIs(schemas["detect_ai_reviewers"]["probe_local_http"]["default"], True)
        review = schemas["review_session_transcripts"]
        self.assertIs(review["consent_send_to_ai"]["default"], False)
        self.assertIn("api", review["ai_provider"]["enum"])
        self.assertNotIn("ai_api_key", review)
        self.assertEqual(scan["structuredContent"]["items"][0]["id"], "cx_logs")
        self.assertEqual(len(inspect["structuredContent"]["preview"]["samples"]), 1)
        self.assertEqual(running["structuredContent"]["running_tools"][0]["tool"], "codex")
        args = {k: plan["structuredContent"][k] for k in ("plan_id", "confirm_token")}
        self.assertTrue(self.log.exists())
        notification = call(None, "apply_cache_clean", **args, allow_running=True)
        blocked, = self.send(notification, call(7, "apply_cache_clean", **args), running=True)
        self.assertEqual(blocked["result"]["structuredContent"]["status"], "blocked_running")
        self.assertTrue(self.log.exists())
        applied, replay = self.send(call(8, "apply_cache_clean", **args), call(9, "apply_cache_clean", **args))
        self.assertEqual(applied["result"]["structuredContent"]["trashed_bytes"], 2048)
        self.assertTrue(replay["result"]["isError"])
        self.assertFalse(self.log.exists())
        self.assertTrue(self.session.exists())

    def test_invalid_requests_and_json(self):
        responses = self.send(
            rpc("x", "missing"), call(1, "scan_ai_caches", limit=False),
            call(2, "inspect_cache_rule", rule_id="missing"), call(3, "plan_cache_clean", rules=[]),
            call(4, "plan_cache_clean", rules=[{"id": "cc_cache", "age": True}]),
            call(5, "apply_cache_clean", plan_id="a", confirm_token="b", allow_running="true"),
            call(6, "check_running_ai_tools", tools=["missing"]), call(7, "other"),
            call(8, "plan_cache_clean", path=self.home), call(9, "apply_cache_clean", plan_id="a"),
            call(10, "detect_ai_reviewers", probe_local_http=1),
            call(11, "review_session_transcripts", consent_send_to_ai="true"),
            call(12, "review_session_transcripts", ai_api_key="not-allowed"),
            call(13, "review_session_transcripts", ai_provider="invalid"))
        self.assertEqual([r["error"]["code"] for r in responses], [-32601] + [-32602] * 13)
        raw = self.cli("--mcp", stdin=b'{\n{"id":1,"id":2}\n[]\n')
        self.assertEqual([json.loads(line)["error"]["code"] for line in raw.splitlines()],
                         [-32700, -32700, -32600])
        self.assertFalse(Path(self.root, "plans").exists())

    def test_content_length_byte_framing(self):
        def frame(msg):
            body = json.dumps(msg, ensure_ascii=False).encode()
            return f"Content-Length: {len(body)}\r\n\r\n".encode() + body

        data = frame(rpc("中文", "initialize")) + frame(rpc(None, "notifications/initialized"))
        data += frame(call(2, "plan_cache_clean", rules="cx_logs:30"))
        out = self.cli("--mcp", stdin=data).encode()
        for rid in ("中文", 2):
            header, out = out.split(b"\r\n\r\n", 1)
            self.assertTrue(header.startswith(b"Content-Length: "))
            n = int(header.split(b":")[1])
            response, out = json.loads(out[:n]), out[n:]
            self.assertEqual(response["id"], rid)
            self.assertIn("result", response)
        self.assertEqual(out, b"")
        self.assertTrue(self.log.exists())


if __name__ == "__main__":
    unittest.main()
