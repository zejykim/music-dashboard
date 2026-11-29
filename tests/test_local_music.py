import shutil
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routers import audio, local, radio, youtube
from app.version import APP_VERSION


@pytest.fixture(autouse=True)
def isolated_local_state(tmp_path, monkeypatch):
    monkeypatch.setenv("MUSIC_DASHBOARD_LOCAL_DIRS", str(tmp_path))
    monkeypatch.setattr(local, "IS_WINDOWS", True)
    monkeypatch.setattr(youtube, "IS_WINDOWS", True)
    monkeypatch.setattr(radio, "IS_WINDOWS", True)
    local._local_process = None
    local._queue = []
    local._current_index = -1
    local._is_paused = False
    local._shuffle_enabled = False
    local._repeat_mode = "off"
    local._last_played_at = 0.0
    youtube._is_loading_play = False
    youtube._loading_title = ""
    youtube._current_track = None
    radio._is_loading_radio = False
    radio._loading_channel_name = ""
    radio._current_channel_id = None
    yield tmp_path
    local._local_process = None
    local._queue = []
    local._current_index = -1
    youtube._is_loading_play = False
    youtube._loading_title = ""
    radio._is_loading_radio = False
    radio._loading_channel_name = ""


def test_app_version_is_1_4_1():
    assert APP_VERSION == "1.4.1"


def test_local_path_traversal_blocked(tmp_path):
    client = TestClient(app)
    res_etc = client.get("/api/local/browse", params={"path": "/etc"})
    assert res_etc.status_code == 403

    res_parent = client.get("/api/local/browse", params={"path": f"{tmp_path}/../../etc/passwd"})
    assert res_parent.status_code == 403


def test_local_recursive_folder_and_multifile_queue(tmp_path):
    album1 = tmp_path / "Artist" / "Album1"
    album2 = tmp_path / "Artist" / "Album2"
    album1.mkdir(parents=True)
    album2.mkdir(parents=True)

    f1 = album1 / "02 Track Two.flac"
    f2 = album1 / "01 Track One.flac"
    f3 = album2 / "03 Bonus.mp3"
    ignored = album1 / "cover.jpg"
    for p in (f1, f2, f3, ignored):
        p.write_bytes(b"data")

    ignored_dir = tmp_path / "System Volume Information"
    eadir = tmp_path / "@eaDir"
    ignored_dir.mkdir()
    eadir.mkdir()
    (ignored_dir / "sys.flac").write_bytes(b"data")
    (eadir / "meta.mp3").write_bytes(b"data")

    client = TestClient(app)

    # Browse root shows Artist folder and ignores System Volume Information / @eaDir
    res_browse = client.get("/api/local/browse", params={"path": str(tmp_path)})
    assert res_browse.status_code == 200
    assert [d["name"] for d in res_browse.json()["folders"]] == ["Artist"]

    # Append mode when stopped adds tracks WITHOUT auto-starting playback
    res_append_stopped = client.post(
        "/api/local/play",
        json={"paths": [str(f2)], "mode": "append"},
    )
    assert res_append_stopped.status_code == 200
    assert res_append_stopped.json()["added_count"] == 1
    assert res_append_stopped.json()["is_playing"] is False
    st_stopped = client.get("/api/local/status").json()
    assert st_stopped["is_playing"] is False
    assert len(st_stopped["queue"]) == 1
    assert st_stopped["current_index"] == 0

    # Re-appending the same file does not duplicate queue entries
    res_dup = client.post("/api/local/play", json={"paths": [str(f2)], "mode": "append"})
    assert res_dup.status_code == 200
    assert res_dup.json()["added_count"] == 0
    assert res_dup.json()["queue_length"] == 1

    # Recursive folder play collects Album1 + Album2 audio files in natural order, skipping non-audio
    res_play = client.post(
        "/api/local/play",
        json={"paths": [str(tmp_path / "Artist")], "mode": "replace"},
    )
    assert res_play.status_code == 200
    data = res_play.json()
    assert data["queue_length"] == 3

    st = client.get("/api/local/status").json()
    assert st["is_playing"] is True
    assert [t["name"] for t in st["queue"]] == [
        "01 Track One.flac",
        "02 Track Two.flac",
        "03 Bonus.mp3",
    ]
    assert st["current_track"]["name"] == "01 Track One.flac"

    # Append mode & mode toggle & remove & clear
    extra = tmp_path / "Single.wav"
    extra.write_bytes(b"wav")
    res_append = client.post("/api/local/play", json={"paths": [str(extra)], "mode": "append"})
    assert res_append.status_code == 200
    assert res_append.json()["queue_length"] == 4

    res_mode = client.post("/api/local/mode", json={"shuffle": True, "repeat": "all"})
    assert res_mode.status_code == 200
    assert res_mode.json() == {"status": "ok", "shuffle": True, "repeat": "all"}

    res_remove = client.post("/api/local/queue/remove", json={"index": 1})
    assert res_remove.status_code == 200
    assert len(res_remove.json()["queue"]) == 3

    res_clear = client.post("/api/local/queue/clear")
    assert res_clear.status_code == 200
    assert res_clear.json()["queue"] == []


@pytest.mark.asyncio
async def test_audio_transport_shows_youtube_loading_notice():
    youtube._is_loading_play = True
    youtube._loading_title = "테스트 유튜브 음원"
    transport = await audio.get_transport_status([])
    assert transport.state == "loading"
    assert transport.active_source == "youtube"
    assert "추출" in transport.source_label
    assert "테스트 유튜브 음원" in transport.title
    assert "잠시만 기다려주세요" in transport.title


def test_local_queue_pruned_when_usb_files_disappear(tmp_path):
    usb_a = tmp_path / "usb_a"
    usb_b = tmp_path / "usb_b"
    usb_a.mkdir()
    usb_b.mkdir()
    track_a = usb_a / "a1.mp3"
    track_b = usb_b / "b1.flac"
    track_a.write_bytes(b"a")
    track_b.write_bytes(b"b")

    client = TestClient(app)
    res_play = client.post("/api/local/play", json={"paths": [str(track_a), str(track_b)], "mode": "replace"})
    assert res_play.status_code == 200
    assert res_play.json()["queue_length"] == 2
    st_initial = client.get("/api/local/status").json()
    assert st_initial["is_playing"] is True
    assert len(st_initial["queue"]) == 2

    shutil.rmtree(usb_a)
    res_after_a = client.get("/api/local/status")
    assert res_after_a.status_code == 200
    body_a = res_after_a.json()
    assert body_a["is_playing"] is False
    assert [t["name"] for t in body_a["queue"]] == ["b1.flac"]
    assert body_a["current_index"] == 0

    shutil.rmtree(usb_b)
    res_after_b = client.get("/api/local/status")
    assert res_after_b.status_code == 200
    body_b = res_after_b.json()
    assert body_b["is_playing"] is False
    assert body_b["queue"] == []
    assert body_b["current_index"] == -1


def test_corked_airplay_stream_hidden_from_active_streams():
    corked = {"id": 1, "source_key": "airplay", "corked": True}
    live = {"id": 2, "source_key": "bluetooth", "corked": False, "audible": True}
    items = audio._build_active_streams([corked, live])
    assert [i.id for i in items] == [2]
