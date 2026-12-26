"""Testes do modo standalone para LXC e Virtual Node TCP."""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

MAIN_DIR = Path(__file__).parent.parent / "integrations" / "standalone-meshtastic"
sys.path.insert(0, str(MAIN_DIR))
sys.path.insert(0, str(MAIN_DIR / "src"))

with patch("logging.basicConfig"):
    import main as main_module
    from main import DefesaCivilAlertasStandalone

from config_manager import ConfigManager
from state_manager import StateManager
from core import FEED_URL
from core.rss_parser import RSSParser, parse_pub_date

OLD = "Mon, 01 Jan 2024 10:00:00 +0000"
MID = "Mon, 01 Jan 2024 09:00:00 -0300"  # 12:00 UTC
NEW = "Mon, 01 Jan 2024 14:00:00 GMT"


def alert(guid, date=OLD, region="Grande Florianópolis"):
    return {
        "guid": guid,
        "title": f"ALERTA - {guid}",
        "content": f"Alerta para {region}.",
        "link": f"https://example.com/{guid}",
        "pub_date": date,
        "seen_at": "2024-01-01T12:00:00",
    }


def feed_xml(items):
    entries = []
    for item in items:
        date = "" if item["pub_date"] is None else f"<pubDate>{item['pub_date']}</pubDate>"
        entries.append(
            f"<item><title>{item['title']}</title><guid>{item['guid']}</guid>"
            f"<link>{item['link']}</link>{date}"
            f"<content:encoded>{item['content']}</content:encoded></item>"
        )
    return ('<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>' + "".join(entries) + "</channel></rss>").encode("utf-8")


def write_config(tmp_path, data):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def make_app(tmp_path, state=None, feed=None, region_filter=None):
    state_config = {"file": str(tmp_path / "state.json"), "max_history": 10}
    state_config.update(state or {})
    data = {
        "meshtastic": {
            "connection_type": "tcp",
            "tcp_host": "127.0.0.1",
            "tcp_port": 4404,
        },
        "state": state_config,
        "logging": {"level": "INFO", "file": None},
    }
    if feed is not None:
        data["feed"] = feed
    if region_filter is not None:
        data["region_filter"] = region_filter
    path = write_config(tmp_path, data)
    with patch("logging.basicConfig"):
        app = DefesaCivilAlertasStandalone(str(path))
    app.mesh = MagicMock()
    app.mesh.resolve_channel_id.return_value = 0
    app.mesh.send_alert.return_value = True
    app.mesh.send_to_channel.return_value = True
    app.running = True
    return app


@pytest.fixture(autouse=True)
def no_delays(monkeypatch):
    monkeypatch.setattr(main_module, "CHANNEL_LINK_DELAY_SECONDS", 0)
    monkeypatch.setattr(main_module, "CHANNEL_ALERT_BATCH_DELAY_SECONDS", 0)
    monkeypatch.setattr(main_module.time, "sleep", lambda _: None)


def set_feed(app, items):
    app.rss_parser.fetch_feed = MagicMock(return_value=feed_xml(items))


def capture_sends(app):
    sent = []

    def send(item, channel_id):
        sent.append(item["guid"])
        return True

    app.send_alert_to_channel = MagicMock(side_effect=send)
    return sent


def assert_no_channel_messages(app):
    app.mesh.send_alert.assert_not_called()
    app.mesh.send_to_channel.assert_not_called()


FLORIPA = {
    "enabled": True,
    "mode": "both",
    "mesorregioes": ["Grande Florianópolis"],
    "municipios": [],
}


def test_default_and_example_feed_urls(tmp_path):
    expected = "https://defesacivil.sc.gov.br/categoria/alerta/feed/"
    assert FEED_URL == expected
    assert RSSParser().feed_url == expected
    config = ConfigManager(str(tmp_path / "missing.yaml"))
    assert config.get("feed.url") == expected
    assert config.get("state.seed_on_first_run") is True
    example = yaml.safe_load((MAIN_DIR / "config.example.yaml").read_text(encoding="utf-8"))
    assert example["feed"]["url"] == expected
    assert example["state"]["seed_on_first_run"] is True


@pytest.mark.parametrize(
    "mesh, expected",
    [
        ({}, 4403),
        ({"tcp_port": 4404}, 4404),
        ({"port": 4405}, 4405),
        ({"tcp_port": 4404, "port": 4405}, 4404),
        ({"tcp_port": 4404, "port": None}, 4404),
    ],
)
def test_tcp_port_configuration(tmp_path, mesh, expected):
    data = {"meshtastic": {"connection_type": "tcp", "tcp_host": "127.0.0.1", **mesh}}
    config = ConfigManager(str(write_config(tmp_path, data)))
    assert config.validate()
    assert config.get("meshtastic.tcp_port") == expected
    assert config.validate()
    assert config.get("meshtastic.tcp_port") == expected


def test_config_instances_do_not_share_or_mutate_defaults(tmp_path):
    path = write_config(
        tmp_path,
        {"meshtastic": {"connection_type": "tcp", "tcp_host": "127.0.0.1", "tcp_port": 4404}},
    )
    first = ConfigManager(str(path))
    first.config["region_filter"]["municipios"].append("Florianópolis")
    second = ConfigManager(str(tmp_path / "missing.yaml"))

    assert first.get("meshtastic.tcp_port") == 4404
    assert second.get("meshtastic.connection_type") == "serial"
    assert second.get("meshtastic.tcp_port") == 4403
    assert second.get("region_filter.municipios") == []
    assert ConfigManager.DEFAULT_CONFIG["meshtastic"]["port"] is None
    assert ConfigManager.DEFAULT_CONFIG["meshtastic"]["tcp_port"] == 4403


def test_configured_feed_url_is_used(tmp_path):
    custom = "https://example.com/custom-feed/"
    app = make_app(tmp_path, feed={"url": custom})
    assert app.rss_parser.feed_url == custom


@pytest.mark.parametrize("value", ["", None])
def test_empty_feed_url_falls_back_to_default(tmp_path, value):
    with patch.object(ConfigManager, "validate", return_value=True):
        app = make_app(tmp_path, feed={"url": value})
    assert app.rss_parser.feed_url == FEED_URL


@pytest.mark.parametrize(
    "value, expected",
    [
        (OLD, datetime(2024, 1, 1, 10, 0, tzinfo=timezone.utc)),
        (MID, datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)),
        (NEW, datetime(2024, 1, 1, 14, 0, tzinfo=timezone.utc)),
        ("Mon, 01 Jan 2024 10:00:00", datetime(2024, 1, 1, 10, 0, tzinfo=timezone.utc)),
        ("Mon, 01 Jan 2024 10:00:00 -0000", datetime(2024, 1, 1, 10, 0, tzinfo=timezone.utc)),
    ],
)
def test_parse_pub_date_normalizes_to_utc(value, expected):
    parsed = parse_pub_date(value)
    assert parsed == expected
    assert parsed.utcoffset().total_seconds() == 0


@pytest.mark.parametrize("value", [None, "", "   ", "data inválida", "Mon, 32 Jan 2024 10:00:00 GMT", 123])
def test_parse_pub_date_invalid(value):
    assert parse_pub_date(value) is None


def test_parser_sorts_feed_newest_first_with_invalid_dates_last():
    items = [
        alert("invalid", "data inválida"),
        alert("old", OLD),
        alert("missing", None),
        alert("new", NEW),
        alert("mid", MID),
        alert("mid-tie", "Mon, 01 Jan 2024 12:00:00 +0000"),
    ]
    parser = RSSParser()
    parsed, _, _, _ = parser.parse_feed(feed_xml(items))
    expected = ["new", "mid", "mid-tie", "old", "invalid", "missing"]
    assert [item["guid"] for item in parsed] == expected
    assert [item["guid"] for item in parser.last_items] == expected
    assert [item["guid"] for item in parser.get_new_items()] == expected


def test_batch_is_sent_in_chronological_order(tmp_path):
    app = make_app(tmp_path)
    app.state_manager.state.sent_guids = ["seed"]
    sent = capture_sends(app)
    items = [
        alert("new", NEW),
        alert("invalid", "inválida"),
        alert("old", OLD),
        alert("mid", MID),
    ]
    app.rss_parser.parse_and_fetch = MagicMock(return_value=(items, None, 1, 15))

    app.check_feed()

    assert sent == ["old", "mid", "new", "invalid"]
    assert app.state_manager.state.sent_guids == ["seed", "old", "mid", "new", "invalid"]
    assert [a["guid"] for a in app.state_manager.get_alerts()] == ["new", "mid", "old", "invalid"]
    app.mesh.send_alert.assert_called_once()


def test_state_history_is_sorted_deduplicated_and_truncated(tmp_path):
    path = tmp_path / "state.json"
    manager = StateManager(str(path), max_history=3)
    manager.add_alert(alert("mid", MID), max_history=3)
    manager.add_alert(alert("new", NEW), max_history=3)
    manager.add_alert(alert("invalid", "inválida"), max_history=3)
    manager.add_alert(alert("old", OLD), max_history=3)
    manager.add_alert(alert("mid", MID), max_history=3)

    assert [a["guid"] for a in manager.get_alerts()] == ["new", "mid", "old"]
    assert [a["guid"] for a in manager.get_latest_alerts(2)] == ["new", "mid"]
    assert manager.save()

    data = json.loads(path.read_text(encoding="utf-8"))
    data["alerts"] = [
        alert("old", OLD),
        alert("invalid", None),
        alert("new", NEW),
        alert("old", OLD),
        alert("mid", MID),
    ]
    path.write_text(json.dumps(data), encoding="utf-8")

    loaded = StateManager(str(path), max_history=3)
    assert [a.guid for a in loaded.state.alerts] == ["new", "mid", "old"]

    loaded.state.alerts.reverse()
    loaded.state.alerts.append(loaded.state.alerts[0])
    assert [a["guid"] for a in loaded.get_latest_alerts(3)] == ["new", "mid", "old"]


def test_first_run_seeds_without_sending_and_restart_sends_only_new(tmp_path, caplog):
    app = make_app(tmp_path, state={"max_history": 2})
    initial = [alert("old", OLD), alert("new", NEW), alert("mid", MID)]
    set_feed(app, initial)

    with caplog.at_level("INFO"):
        app.check_feed()

    assert_no_channel_messages(app)
    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert set(saved["sent_guids"]) == {"old", "mid", "new"}
    assert saved["ignored_guids"] == []
    assert [a["guid"] for a in saved["alerts"]] == ["new", "mid"]
    assert "Primeira execução" in caplog.text
    assert not list(tmp_path.glob("*.tmp"))

    app.handle_dm_alerts_request({"from": 12345, "fromId": "!abc123"}, None)
    dm_text = " ".join(str(c) for c in app.mesh.send_direct_message.call_args_list)
    assert "new" in dm_text

    restarted = make_app(tmp_path, state={"max_history": 2})
    sent = capture_sends(restarted)
    set_feed(restarted, initial + [alert("latest", "Tue, 02 Jan 2024 10:00:00 +0000")])
    restarted.check_feed()

    assert sent == ["latest"]
    restarted.mesh.send_alert.assert_called_once()

    restarted.check_feed()
    assert sent == ["latest"]


def test_first_run_empty_feed_does_not_initialize_state(tmp_path):
    app = make_app(tmp_path)
    set_feed(app, [])
    app.check_feed()

    assert app.state_manager.state.sent_guids == []
    assert app.state_manager.state.ignored_guids == []
    assert app.state_manager.state.alerts == []
    assert not (tmp_path / "state.json").exists()
    assert_no_channel_messages(app)

    set_feed(app, [alert("first", OLD)])
    app.check_feed()
    assert app.state_manager.state.sent_guids == ["first"]
    assert_no_channel_messages(app)


def test_first_run_respects_region_filter(tmp_path):
    app = make_app(tmp_path, region_filter=FLORIPA)
    items = [
        alert("outside", NEW, "Oeste Catarinense"),
        alert("inside", OLD, "Grande Florianópolis"),
    ]
    set_feed(app, items)
    app.check_feed()

    assert_no_channel_messages(app)
    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert saved["sent_guids"] == ["inside"]
    assert saved["ignored_guids"] == ["outside"]
    assert [a["guid"] for a in saved["alerts"]] == ["inside"]

    app.handle_dm_alerts_request({"from": 12345, "fromId": "!abc123"}, None)
    dm_text = " ".join(str(c) for c in app.mesh.send_direct_message.call_args_list)
    assert "inside" in dm_text
    assert "outside" not in dm_text


def test_first_run_with_only_ignored_alerts_initializes_state(tmp_path):
    app = make_app(tmp_path, region_filter=FLORIPA)
    outside = alert("outside", OLD, "Oeste Catarinense")
    set_feed(app, [outside])
    app.check_feed()

    assert app.state_manager.state.sent_guids == []
    assert app.state_manager.state.ignored_guids == ["outside"]
    assert app.state_manager.state.alerts == []
    assert_no_channel_messages(app)

    restarted = make_app(tmp_path, region_filter=FLORIPA)
    sent = capture_sends(restarted)
    set_feed(restarted, [outside, alert("inside", NEW)])
    restarted.check_feed()
    assert sent == ["inside"]


def test_seed_on_first_run_can_be_disabled(tmp_path):
    app = make_app(tmp_path, state={"seed_on_first_run": False})
    sent = capture_sends(app)
    set_feed(app, [alert("new", NEW), alert("old", OLD)])
    app.check_feed()

    assert sent == ["old", "new"]
    app.mesh.send_alert.assert_called_once()
