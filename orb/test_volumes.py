import threading

from orb import PLUGIN_ROOT, volumes
from orb.engine_wire import hold_lock
from orb.volumes import VOLUME_MAX, VOLUME_MIN, save_volume, voice_key, volume_for, volumes_path


def test_a_voice_is_keyed_by_what_is_configured_else_by_what_the_menu_marks():
    assert voice_key("bob", "bob") == "bob"
    assert voice_key("unlisted", None) == "unlisted"
    assert voice_key(None, "ann") == "ann"
    assert voice_key(None, None) == ""
    assert voice_key({"b": 0.5, "a": 0.5}, None) == voice_key({"a": 0.5, "b": 0.5}, None) != voice_key({"a": 1.0}, None)


def test_a_volume_belongs_to_one_engines_voice(tmp_path):
    save_volume(tmp_path, "kokoro", "ann", 2.0)
    save_volume(tmp_path, "other", "ann", 0.75)
    assert volume_for(tmp_path, "kokoro", "ann") == 2.0
    assert volume_for(tmp_path, "other", "ann") == 0.75
    assert volume_for(tmp_path, "kokoro", "bob") == 1.0


def test_a_broken_or_hand_edited_file_does_not_break_the_volume(tmp_path):
    path = volumes_path(tmp_path)
    path.parent.mkdir(parents=True)
    for text in ("{", "[]", '{"kokoro": 2}', '{"kokoro": {"ann": "loud"}}', '{"kokoro": {"ann": NaN}}'):
        path.write_text(text, encoding="utf-8")
        assert volume_for(tmp_path, "kokoro", "ann") == 1.0
    path.write_text('{"kokoro": {"ann": 50}}', encoding="utf-8")
    assert volume_for(tmp_path, "kokoro", "ann") == VOLUME_MAX
    path.write_text("{", encoding="utf-8")
    save_volume(tmp_path, "kokoro", "ann", 2.0)
    assert volume_for(tmp_path, "kokoro", "ann") == 2.0


def test_a_volume_file_that_is_not_utf_8_reads_as_none_saved_and_can_be_saved_over(tmp_path):
    path = volumes_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes('{"kokoro": {"ann": 2}}'.encode("utf-16"))
    assert volume_for(tmp_path, "kokoro", "ann") == 1.0
    save_volume(tmp_path, "kokoro", "ann", 1.5)
    assert volume_for(tmp_path, "kokoro", "ann") == 1.5


def test_a_save_that_another_orb_keeps_waiting_is_logged_and_leaves_the_file_alone(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(volumes, "LOCK_WAIT_S", 0.05)
    path = volumes_path(tmp_path)
    with hold_lock(path.with_suffix(".lock")):
        save_volume(tmp_path, "kokoro", "ann", 2.0)
    assert not path.exists()
    assert [record.levelname for record in caplog.records] == ["WARNING"]


def test_a_save_waits_for_another_orbs_save_and_keeps_both(tmp_path):
    path = volumes_path(tmp_path)
    saving = threading.Thread(target=save_volume, args=(tmp_path, "kokoro", "bob", 2.0))
    with hold_lock(path.with_suffix(".lock")):
        saving.start()
        saving.join(0.3)
        assert saving.is_alive() and not path.exists()
        path.write_text('{"kokoro": {"ann": 1.5}}', encoding="utf-8")
    saving.join(5)
    assert (volume_for(tmp_path, "kokoro", "ann"), volume_for(tmp_path, "kokoro", "bob")) == (1.5, 2.0)


def test_the_slider_and_the_player_hold_the_servers_range():
    page = (PLUGIN_ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert f'id="volume" type="range" min="{VOLUME_MIN:g}" max="{VOLUME_MAX:g}"' in page
    assert f"const VOLUME_MAX = {VOLUME_MAX:g};" in (PLUGIN_ROOT / "web" / "volume.js").read_text(encoding="utf-8")
