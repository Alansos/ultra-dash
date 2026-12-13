"""Clean-line chart config: daily-granularity line charts carry no
per-point dot markers (90 daily dots read as a crowded blob, Alan
Dec 13), while hover/tap still reveals exact values. Sparse
per-race charts keep their markers - each dot there is a race."""

from pathlib import Path

TEMPLATES = Path(__file__).resolve().parent.parent / "app" / "templates"


def _template(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def test_pmc_and_hrv_lines_have_no_point_dots():
    text = _template("index.html")
    # CTL, ATL, and HRV datasets: clean lines, hover marker kept.
    assert text.count("pointRadius: 0, pointHoverRadius: 4") == 3
    # HRV baseline: no dots, no hover dot either.
    assert "pointRadius: 0, pointHoverRadius: 0" in text
    # Tap anywhere shows that day's exact values (touch tooltip).
    assert text.count(
        "interaction: { mode: 'index', intersect: false }") == 2
    # CTL solid / ATL dashed distinction and legend stay.
    assert "label: 'CTL (fitness)'" in text
    assert "label: 'ATL (fatigue)'" in text
    assert "borderDash: [5, 5]" in text


def test_rolling_volume_lines_have_no_point_dots():
    for name in ("activities.html", "share.html"):
        text = _template(name)
        assert "pointRadius: 0, pointHoverRadius: 4" in text, name
        assert ("interaction: { mode: 'index', intersect: false }"
                in text), name


def test_fade_trend_keeps_per_race_markers():
    # One point per race is sparse; the dot is the data, keep it.
    text = _template("race_plan.html")
    assert "pointRadius: 3, pointHoverRadius: 5" in text
