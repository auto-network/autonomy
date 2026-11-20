"""The host image's build check, run in-process against the real app: the
Dockerfile's ``RUN python3 -m tools.fleet.hostsvc.smoke`` is where a change
to the session routes' caller scope would otherwise first fail (it did:
dd29c9345 made them org-only and no host image built after it)."""

from tools.fleet.hostsvc import smoke


def test_the_image_smoke_check_passes_against_the_real_session_app(capsys):
    assert smoke.main() == 0, capsys.readouterr().err
