"""What a device reports about its folders is bounded and advisory (design PAI-PLG-015, 5.1)."""

from pai.files import KnownFolder, KnownFoldersReport


def test_only_the_fixed_folder_names_and_absolute_paths_are_kept():
    report = KnownFoldersReport.model_validate(
        {
            "folders": {
                "downloads": "/storage/emulated/0/Download/",
                "documents": "relative/Documents",  # not absolute
                "secrets": "/etc/shadow",  # not a known name
                "pictures": "/p\x00ictures",  # NUL
                "music": "/m" + "x" * 600,  # too long
                "home": "/home/amy/../amy",
            },
            "volumes": ["/storage/1234-ABCD", "sdcard", *[f"/v{i}" for i in range(20)]],
        }
    )
    assert report.folders == {
        KnownFolder.DOWNLOADS: "/storage/emulated/0/Download",
        KnownFolder.HOME: "/home/amy",
    }
    assert report.volumes[0] == "/storage/1234-ABCD" and len(report.volumes) <= 8 and "sdcard" not in report.volumes


def test_garbage_shapes_become_an_empty_report_not_an_error():
    for payload in (
        {},
        {"folders": "x", "volumes": 3},
        {"folders": [], "volumes": None},
        {"folders": {"downloads": 5}},
    ):
        report = KnownFoldersReport.model_validate(payload)
        assert report.folders == {} and report.volumes == []
