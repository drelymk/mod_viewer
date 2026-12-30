from viewer_app import parse_args


def test_parse_args_without_startup_mod():
    args = parse_args([])

    assert args.mod_folder is None
    assert args.disabled_ini is False


def test_parse_args_accepts_path_with_spaces_and_disabled_ini():
    args = parse_args([r"fixture directory/source 01", "--disabled-ini"])

    assert args.mod_folder == r"fixture directory/source 01"
    assert args.disabled_ini is True


def test_parse_args_reuse_window_is_opt_in():
    assert parse_args([]).reuse_window is False
    assert parse_args(["--reuse-window", "fixture-dir"]).reuse_window is True


def test_main_hands_off_or_falls_back_to_a_new_window(monkeypatch, tmp_path):
    import viewer_app

    monkeypatch.chdir(tmp_path)
    mod = str(tmp_path)
    events = []

    monkeypatch.setattr(viewer_app.webview2, "is_installed", lambda: True)
    monkeypatch.setattr(viewer_app.server, "start", lambda: "http://127.0.0.1:1/")
    monkeypatch.setattr(
        viewer_app.webview, "create_window", lambda *a, **k: events.append("window")
    )
    monkeypatch.setattr(viewer_app.webview, "start", lambda: events.append("loop"))
    monkeypatch.setattr(viewer_app, "ModViewerAPI", lambda **k: events.append(k["startup_mod"]) or type("Api", (), {
        "_shutdown": staticmethod(lambda: events.append("shutdown")),
        "_receive_launch_request": staticmethod(lambda request: None)})())
    monkeypatch.setattr(
        viewer_app.instance,
        "forward",
        lambda path, disabled: events.append(("forward", path, disabled)) or False,
    )
    monkeypatch.setattr(
        viewer_app.instance, "serve", lambda handler: lambda: events.append("host-closed")
    )

    assert viewer_app.main(["."]) == 0
    assert events == [mod, "window", "loop", "shutdown", "host-closed"]

    events.clear()
    assert viewer_app.main([".", "--reuse-window", "--disabled-ini"]) == 0
    assert events == [
        ("forward", mod, True),
        mod,
        "window",
        "loop",
        "shutdown",
        "host-closed",
    ]

    events.clear()
    monkeypatch.setattr(
        viewer_app.instance,
        "forward",
        lambda path, disabled: events.append(("forward", path, disabled)) or True,
    )
    assert viewer_app.main([".", "--reuse-window"]) == 0
    assert events == [("forward", mod, False)]
