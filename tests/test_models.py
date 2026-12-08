from app.models import is_mayhem, is_pumpfun, launchpad_excluded, text_value


def test_text_value_handles_string_and_none():
    assert text_value("pump.fun") == "pump.fun"
    assert text_value(None) == ""
    assert text_value("") == ""


def test_text_value_handles_dict_launchpad():
    # Jupiter kadang mengembalikan objek, bukan string; dulu ini bikin `.lower()` crash.
    assert text_value({"id": "pump-fun", "name": "pump.fun"}) == "pump.fun"
    assert text_value({"id": "meteora-dbc"}) == "meteora-dbc"
    assert text_value({}) == ""


def test_is_pumpfun_survives_dict_launchpad():
    assert is_pumpfun({"name": "pump.fun"}) is True
    assert is_pumpfun({"id": "pump-fun"}) is True
    assert is_pumpfun(None) is False
    assert is_pumpfun({"name": "raydium"}) is False


def test_launchpad_excluded_survives_dict_launchpad():
    excluded = ["meteora dbc", "dynamic bc"]
    assert launchpad_excluded({"name": "Meteora DBC"}, excluded) is True
    assert launchpad_excluded({"name": "pump.fun"}, excluded) is False
    assert launchpad_excluded(None, excluded) is False


def test_mayhem_requires_pumpfun():
    class Snap:
        mayhem_mode = False
        total_supply = 2_000_000_000
        launchpad = {"name": "pump.fun"}

    assert is_mayhem(Snap()) is True

    Snap.launchpad = "raydium"
    assert is_mayhem(Snap()) is False
