"""The eval runner must not be able to touch a real account's things."""

import subprocess
from pathlib import Path

from app.config import settings

ROOT = Path(__file__).parents[1]


def test_the_eval_user_can_never_be_a_real_account():
    from evals import run

    # Cloud computers are named after the user id on the shared manager. Real ids count up from 1.
    assert run.USER_ID < 0


def test_buysen_accounts_made_by_a_run_are_written_down(tmp_path, monkeypatch):
    from evals import run

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    names = [run.buysen_account(), run.buysen_account()]
    assert (tmp_path / "buysen-users.txt").read_text().split() == names and names[0] != names[1]


def test_cleanup_goes_by_exact_names_in_a_folder_of_its_own():
    script = (ROOT / "evals" / "run.sh").read_text()
    assert "LIKE" not in script and "mktemp -d" in script and "trap cleanup EXIT" in script
    assert "DATA_DIR=/tmp/evals " not in script
    subprocess.run(["bash", "-n", str(ROOT / "evals" / "run.sh")], check=True)
