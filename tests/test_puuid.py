"""롤 클라이언트 PUUID 를 Riot API 에 보내 400 "Exception decrypting" 이 나던 문제 회귀 테스트."""

import csv
import json

import pytest

from lolrec import config
from lolrec.config import Settings, is_client_puuid, load_settings
from lolrec.exporter import export_games
from lolrec.riot.api import RiotApiError
from lolrec.storage import Storage

from .fakes import ME, make_match, make_timeline

CLIENT_PUUID = "40d96e7f-1d6c-537b-878c-627ad6b26374"


@pytest.fixture
def settings_path(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(config, "settings_file", lambda: path)  # 실제 %APPDATA% 설정을 건드리지 않도록
    return path


class FakeApi:
    def __init__(self, valid_puuid=ME):
        self.valid_puuid = valid_puuid
        self.resolved = []

    def puuid_from_riot_id(self, riot_id):
        self.resolved.append(riot_id)
        return self.valid_puuid

    def match_ids(self, puuid, count=20, start=0, queue=None):
        if puuid != self.valid_puuid:
            raise RiotApiError(400, f"Bad Request - Exception decrypting {puuid}")
        return ["KR_1"]

    def match(self, match_id):
        return make_match(match_id)

    def timeline(self, match_id):
        return make_timeline(minutes=5)


def make_fetcher(tmp_path, settings, api):
    from lolrec.fetcher import MatchFetcher

    st = Storage(tmp_path / "db.sqlite", tmp_path / "data")
    f = MatchFetcher(settings, st)
    f.api = lambda: api
    return f, st


def test_client_puuid_is_dropped_on_load(settings_path):
    assert is_client_puuid(CLIENT_PUUID) and not is_client_puuid(ME) and not is_client_puuid("")
    settings_path.write_text(json.dumps({"puuid": CLIENT_PUUID}), encoding="utf-8")
    assert load_settings(settings_path).puuid == ""
    settings_path.write_text(json.dumps({"puuid": "et3BKN98z8IkGj6jbw6W"}), encoding="utf-8")
    assert load_settings(settings_path).puuid == "et3BKN98z8IkGj6jbw6W"


def test_import_resolves_puuid_from_detected_riot_id(tmp_path, settings_path):
    s = Settings(recordings_dir=str(tmp_path / "rec"), detected_riot_id="나#KR1")
    api = FakeApi()
    f, st = make_fetcher(tmp_path, s, api)
    f._import(20, 420)
    assert api.resolved == ["나#KR1"] and s.puuid == ME
    assert load_settings(settings_path).puuid == ME
    g = st.find_by_match_id("KR_1")
    assert g.api_status == "done" and g.puuid == ME and g.riot_id == "나#KR1"
    st.close()


def test_import_retries_when_saved_puuid_is_rejected(tmp_path, settings_path):
    s = Settings(recordings_dir=str(tmp_path / "rec"), riot_id="나#KR1", puuid="other-key-puuid")
    api = FakeApi()
    f, st = make_fetcher(tmp_path, s, api)
    f._import(20, 420)
    assert api.resolved == ["나#KR1"] and s.puuid == ME
    assert st.find_by_match_id("KR_1").api_status == "done"
    st.close()


def test_apply_match_fixes_client_puuid_and_export_finds_me(tmp_path):
    s = Settings(recordings_dir=str(tmp_path / "rec"))
    f, st = make_fetcher(tmp_path, s, FakeApi())
    # 예전 버전이 녹화 때 남긴 행: 클라이언트 PUUID + Riot ID
    gid = st.create_game(match_id="KR_1", platform="KR", puuid=CLIENT_PUUID, riot_id="나#KR1",
                         status="none", api_status="pending")
    st.save_raw("KR_1", make_match(), make_timeline(minutes=5))

    old = st.get_game(gid)
    export_games(st, [old], tmp_path / "out_old", CLIENT_PUUID)
    with (tmp_path / "out_old" / "participants.csv").open(encoding="utf-8-sig") as fh:
        assert [r["participantId"] for r in csv.DictReader(fh) if r["isMe"] == "True"] == ["1"]

    f._apply_match(gid, make_match(), None)
    assert st.get_game(gid).puuid == ME
    st.close()
