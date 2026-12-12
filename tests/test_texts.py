from asterpipe import texts


def test_commands_and_menu_paths_are_not_split():
    text = (
        'Run `asterpipe doctor --phone "My phone"` now, or go to "Network & internet" → '
        '"Hotspot & tethering" and back.'
    )
    for width in range(20, 70):
        lines = texts.wrap(text, width=width).splitlines()
        assert " ".join(lines) == text
        assert any('`asterpipe doctor --phone "My phone"`' in line for line in lines)
        assert any('"Network & internet" → "Hotspot & tethering"' in line for line in lines)


def test_wrapped_lines_fit_the_width():
    lines = texts.wrap(" ".join([texts.VISIBLE] * 3), "  1. ", "     ").splitlines()
    assert len(lines) > 3
    assert all(len(line) <= texts.WIDTH for line in lines)


def test_lines_that_start_with_a_space_are_kept_as_they_are():
    text = "Type these:\n    `bluetoothctl`\n      `power on`"
    assert texts.wrap(text, "a. ", "   ") == (
        "a. Type these:\n       `bluetoothctl`\n         `power on`"
    )


def test_steps_are_lettered_and_indented_under_their_letter():
    assert texts.lettered("One.", "Two:\n  more") == "a. One.\nb. Two:\n     more"


def test_the_phone_checklist_waits_for_the_laptops_ip():
    text = " ".join(texts.phone_setup(False, 50000).split())
    assert 'wait until it shows the laptop\'s IP. Then tap "Select broadcast"' in text
    assert "When it shows the laptop's IP, start (or restart) the gpsdRelay service" in text


def test_the_phone_checklist_says_how_to_lift_the_battery_limits():
    for tcp in (False, True):
        text = texts.phone_setup(tcp, 50000)
        assert all(path in text for path in texts.BATTERY_PATHS)


def test_the_phone_checklist_says_where_tethering_is():
    for tcp in (False, True):
        text = texts.phone_setup(tcp, 50000)
        assert all(path in text for path in texts.TETHERING_PATHS)
