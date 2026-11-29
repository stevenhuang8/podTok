from podtok_ingest.cli import main


def test_cli_without_command_prints_help(capsys):
    assert main([]) == 0
    assert "podtok-ingest" in capsys.readouterr().out
