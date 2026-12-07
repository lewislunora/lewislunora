"""OpenCode 控制台同步器與橋樑端點測試。"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "oc_control.py"
_spec = importlib.util.spec_from_file_location("oc_control", _SCRIPT)
oc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(oc)


class TestBuildConfig:
    def test_fills_defaults_for_missing_keys(self):
        cfg = oc.build_config({"hero_line1": "新標題"})
        assert cfg["hero_line1"] == "新標題"
        assert cfg["hero_line2"]
        assert len(cfg["showcase_captions"]) == 6

    def test_drops_unknown_keys(self):
        cfg = oc.build_config({"version": 99, "evil": "x", "footer_copy": " 版權 "})
        assert "evil" not in cfg
        assert cfg["version"] == 1
        assert cfg["footer_copy"] == "版權"

    def test_captions_are_stripped_and_capped(self):
        cfg = oc.build_config({"showcase_captions": [" a ", "", "b"] + ["x"] * 20})
        assert cfg["showcase_captions"][0] == "a"
        assert "" not in cfg["showcase_captions"]
        assert len(cfg["showcase_captions"]) == 12

    def test_does_not_mutate_defaults(self):
        original = json.dumps(oc.DEFAULT_CONFIG, ensure_ascii=False)
        oc.build_config({"hero_line1": "改過"})
        assert json.dumps(oc.DEFAULT_CONFIG, ensure_ascii=False) == original


class TestSettingParser:
    def test_parses_json_value(self):
        rows = [{"key": "control_deploy", "value": '{"id": 123}'}]
        assert oc._setting(rows, "control_deploy") == {"id": 123}

    def test_ignores_invalid_json(self):
        rows = [{"key": "control_static", "value": "not json"}]
        assert oc._setting(rows, "control_static") is None

    def test_ignores_missing_key(self):
        assert oc._setting([], "control_deploy") is None


class TestRender:
    def test_renders_config_and_status(self):
        config_text, status_text, status = oc.render(
            {"id": 42, "note": "wesley", "requested_at": "2026-11-29T00:00:00Z"},
            {"hero_line1": "全新標題"},
        )
        cfg = json.loads(config_text)
        saved = json.loads(status_text)
        assert cfg["hero_line1"] == "全新標題"
        assert status["deploy_id"] == saved["deploy_id"] == 42
        assert saved["state"] == "done"
        assert saved["sites"]["github"].startswith("https://")

    def test_write_local(self, tmp_path, monkeypatch):
        monkeypatch.setattr(oc, "LOCAL_CONFIG", tmp_path / "site-config.json")
        monkeypatch.setattr(oc, "LOCAL_STATUS", tmp_path / "control-status.json")
        oc.write_local('{"a": 1}\n', '{"b": 2}\n')
        assert json.loads(oc.LOCAL_CONFIG.read_text("utf-8")) == {"a": 1}
        assert json.loads(oc.LOCAL_STATUS.read_text("utf-8")) == {"b": 2}

    def test_read_request_from_file(self, tmp_path, monkeypatch):
        backup = tmp_path / "db_backup.json"
        backup.write_text(json.dumps({"site_settings": [
            {"key": "control_deploy", "value": '{"id": 99}'},
            {"key": "control_static", "value": '{"hero_line1": "從備份來"}'},
        ]}), "utf-8")
        monkeypatch.setattr(oc, "BACKUP", str(backup))
        deploy, static = oc.read_request(use_origin=False)
        assert deploy["id"] == 99
        assert static["hero_line1"] == "從備份來"


class TestPushPipeline:
    def test_end_to_end_push_does_not_touch_unrelated_work(self, tmp_path, monkeypatch):
        origin = tmp_path / "origin.git"
        work = tmp_path / "work"
        subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
        subprocess.run(["git", "clone", str(origin), str(work)], check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@e.st"], cwd=work, check=True, capture_output=True)
        # CI 的 git 預設分支不一定是 main；明確建立，避免 push origin main 失敗。
        subprocess.run(["git", "checkout", "-B", "main"], cwd=work, check=True, capture_output=True)

        data_dir = work / "docs" / "data"
        data_dir.mkdir(parents=True)
        (data_dir / "db_backup.json").write_text(json.dumps({"site_settings": [
            {"key": "control_deploy", "value": '{"id": 777, "note": "e2e"}'},
            {"key": "control_static", "value": '{"hero_line1": "推送測試標題"}'},
        ]}), "utf-8")
        (work / "docs" / "keep.txt").write_text("不要動我\n", "utf-8")
        subprocess.run(["git", "add", "-A"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "seed"], cwd=work, check=True, capture_output=True)
        subprocess.run(["git", "push", "origin", "main"], cwd=work, check=True, capture_output=True)

        monkeypatch.setattr(oc, "REPO", work)
        monkeypatch.setattr(oc, "LOCAL_CONFIG", data_dir / "site-config.json")
        monkeypatch.setattr(oc, "LOCAL_STATUS", data_dir / "control-status.json")
        monkeypatch.setattr(sys, "argv", ["oc_control.py", "--local-backup"])

        assert oc.main() == 0

        def show(path):
            return subprocess.run(
                ["git", "show", f"origin/main:{path}"], cwd=work,
                check=True, capture_output=True, text=True,
            ).stdout

        cfg = json.loads(show("docs/data/site-config.json"))
        status = json.loads(show("docs/data/control-status.json"))
        assert cfg["hero_line1"] == "推送測試標題"
        assert status["deploy_id"] == 777
        assert show("docs/keep.txt") == "不要動我\n"

        # 同一個 deploy_id 再跑一次不會產生新 commit
        before = subprocess.run(
            ["git", "rev-parse", "origin/main"], cwd=work,
            check=True, capture_output=True, text=True,
        ).stdout
        assert oc.main() == 0
        after = subprocess.run(
            ["git", "rev-parse", "origin/main"], cwd=work,
            check=True, capture_output=True, text=True,
        ).stdout
        assert before == after


class TestControlEndpoints:
    def test_state_requires_admin(self, client):
        assert client.get("/api/control/state").status_code in (401, 403)

    def test_state_returns_empty_for_fresh_db(self, admin_client):
        resp = admin_client.get("/api/control/state")
        assert resp.status_code == 200
        assert "control_static" in resp.json()

    def test_state_returns_saved_request(self, admin_client):
        admin_client.put(
            "/api/site-settings",
            json={"key": "control_deploy", "value": '{"id": 7, "note": "hi"}'},
        )
        data = admin_client.get("/api/control/state").json()
        assert data["control_deploy"]["id"] == 7

    def test_snapshot_requires_admin(self, client):
        assert client.post("/api/control/snapshot").status_code in (401, 403)

    def test_snapshot_returns_ok(self, admin_client):
        resp = admin_client.post("/api/control/snapshot")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

    def test_snapshot_merges_control_keys_into_backup(self, admin_client):
        import marketing_system.config as cfg

        admin_client.put("/api/site-settings", json={"key": "control_static", "value": '{"hero_line1":"A"}'})
        admin_client.put("/api/site-settings", json={"key": "control_deploy", "value": '{"id": 5}'})
        assert admin_client.post("/api/control/snapshot").status_code == 200
        data = json.loads(cfg.DATABASE_BACKUP_PATH.read_text("utf-8"))
        keys = {r.get("key") for r in data.get("site_settings", [])}
        assert {"control_static", "control_deploy"} <= keys
