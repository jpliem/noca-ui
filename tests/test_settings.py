import pytest

from noca_ui.settings import Settings, Store, checked


@pytest.mark.parametrize("bad", [
    {"model_url": "file:///etc/passwd"}, {"model_url": "http://u:p@host/v1"}, {"model_url": "http://host:port/v1"},
    {"vm_ssh": "-oProxyCommand=sh"}, {"vm_ssh": "a b"}, {"files_dir": "/home/../etc"}, {"files_dir": "/a b"}, {"files_dir": "relative"},
    {"desktop_url": "http://host; script-src *"}, {"desktop_url": "http://host/path"}, {"sandbox": "--help"},
    {"default_mode": "anything"}, {"reasoning_effort": "max"}, {"ideas": "text"}, {"rules": 3}, {"other": "x"},
])
def test_refuses_bad_settings(bad):
    with pytest.raises(ValueError):
        checked(bad)


def test_completes_the_model_address():
    assert checked({"model_url": "http://host:11434/"}).model_url == "http://host:11434/v1"
    assert checked({"model_url": "https://host/api/v1/"}).model_url == "https://host/api/v1"


def test_saved_settings_are_read_again(tmp_path):
    Store(tmp_path).save({"model_name": "m", "ideas": ["a", " ", "b"]}, model_key="secret")
    again = Store(tmp_path)
    assert (again.now.model_name, again.now.ideas, again.secret("model.key")) == ("m", ("a", "b"), "secret")


def test_secrets_are_private_and_never_shown(tmp_path):
    store = Store(tmp_path)
    store.save({}, model_key="secret", vnc_password="hidden")
    assert (tmp_path / "model.key").stat().st_mode & 0o777 == 0o600
    shown = store.for_page()
    assert shown["has_key"] and shown["has_vnc_password"] and "secret" not in str(shown) and "hidden" not in str(shown)


def test_a_saved_key_does_not_follow_to_another_server(tmp_path):
    store = Store(tmp_path)
    store.save({"model_url": "http://one/v1"}, model_key="secret")
    store.save({"model_url": "http://one/v2"})
    assert store.secret("model.key") == "secret"
    store.save({"model_url": "http://two/v1"})
    assert store.secret("model.key") == ""


def test_a_refused_change_saves_nothing(tmp_path):
    store = Store(tmp_path)
    with pytest.raises(ValueError):
        store.save({"model_name": "m", "sandbox": "BAD NAME"}, model_key="k")
    assert store.now == Settings() and not store.secret("model.key")
