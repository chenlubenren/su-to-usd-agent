from su_usd.cli import main


def test_no_env_skips_environment_file(monkeypatch, capsys):
    def forbidden(path):
        raise AssertionError("Environment file must not be read")
    monkeypatch.setattr("su_usd.cli.load_env", forbidden)
    assert main(["--no-env", "doctor"]) == 0
    assert 'dependencies' in capsys.readouterr().out
