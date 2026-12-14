import os
import tempfile
import unittest
from pathlib import Path

import select_xcode as xcode


def install(
    path: str,
    version: tuple[int, ...] | None,
    build: str = "",
    sdk: tuple[int, ...] | None = None,
    error: str | None = None,
) -> xcode.XcodeInstall:
    return xcode.XcodeInstall(
        path=Path(path),
        version=version,
        build=build,
        sdk_version=sdk,
        error=error,
    )


class SelectXcodeTests(unittest.TestCase):
    def test_parse_version_and_sdk(self) -> None:
        version, build = xcode.parse_xcodebuild_version(
            "Xcode 27.2\nBuild version 27B52\n"
        )
        self.assertEqual(version, (27, 2))
        self.assertEqual(build, "27B52")
        self.assertEqual(xcode.parse_sdk_version("27.2\n"), (27, 2))

    def test_unreadable_version_output_is_an_error(self) -> None:
        with self.assertRaises(RuntimeError):
            xcode.parse_xcodebuild_version("xcode-select: error\n")
        with self.assertRaises(RuntimeError):
            xcode.parse_sdk_version("iphoneos is not a valid SDK\n")

    def test_newest_xcode_27_wins_over_the_image_default_and_older_majors(self) -> None:
        applications = Path("/Applications")
        chosen = xcode.choose_xcode(
            [
                install("/Applications/Xcode_26.6.app", (26, 6), "17F113", (26, 5)),
                install("/Applications/Xcode_27.1.app", (27, 1), "27A9275", (27, 1)),
                install("/Applications/Xcode_27.2.app", (27, 2), "27B52", (27, 2)),
                install("/Applications/Xcode_27.app", (27, 0), "27A266a", (27, 0)),
            ],
            applications,
        )
        self.assertEqual(chosen.path, Path("/Applications/Xcode_27.2.app"))
        self.assertEqual(chosen.version, (27, 2))

    def test_version_sort_is_numeric_and_ignores_trailing_zeros(self) -> None:
        self.assertLess(xcode.version_sort_key((27, 2)), xcode.version_sort_key((27, 10)))
        self.assertEqual(xcode.version_sort_key((27, 2, 0)), xcode.version_sort_key((27, 2)))
        chosen = xcode.choose_xcode(
            [
                install("/Applications/Xcode_27.2.app", (27, 2), "27B52", (27, 2)),
                install("/Applications/Xcode_27.10.app", (27, 10), "27J1", (27, 10)),
            ],
            Path("/Applications"),
        )
        self.assertEqual(chosen.version, (27, 10))

    def test_a_higher_release_candidate_is_the_one_selected(self) -> None:
        chosen = xcode.choose_xcode(
            [
                install("/Applications/Xcode_27.2.app", (27, 2), "27B52", (27, 2)),
                install(
                    "/Applications/Xcode_27.3_Release_Candidate.app",
                    (27, 3),
                    "27C47",
                    (27, 3),
                ),
            ],
            Path("/Applications"),
        )
        self.assertEqual(chosen.build, "27C47")
        self.assertEqual(chosen.version, (27, 3))

    def test_equal_versions_use_the_build_number(self) -> None:
        self.assertLess(xcode.build_sort_key("27B52"), xcode.build_sort_key("27B100"))
        self.assertLess(xcode.build_sort_key("27B100"), xcode.build_sort_key("27C47"))
        chosen = xcode.choose_xcode(
            [
                install("/Applications/Xcode_27.2.app", (27, 2, 0), "27B52", (27, 2)),
                install("/Applications/Xcode_27.2_newer.app", (27, 2), "27B100", (27, 2, 0)),
            ],
            Path("/Applications"),
        )
        self.assertEqual(chosen.build, "27B100")

    def test_missing_xcode_27_names_what_was_found_and_stops(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            xcode.choose_xcode(
                [install("/Applications/Xcode_26.6.app", (26, 6), "17F113", (26, 5))],
                Path("/Applications"),
            )
        message = str(caught.exception)
        self.assertIn("Xcode 27 with the iOS 27 SDK is not installed", message)
        self.assertIn("The build stops here.", message)
        self.assertIn("Xcode 26.6", message)
        self.assertIn("/Applications/Xcode_26.6.app", message)

    def test_xcode_27_with_an_older_sdk_is_not_usable(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            xcode.choose_xcode(
                [
                    install("/Applications/Xcode_27.1.app", (27, 1), "27A9275", (27, 1)),
                    install("/Applications/Xcode_27.2.app", (27, 2), "27B52", (26, 5)),
                ],
                Path("/Applications"),
            )
        message = str(caught.exception)
        self.assertIn("iOS SDK 26.5", message)
        self.assertIn("iOS 27 SDK is required", message)
        self.assertIn("Xcode_27.2.app", message)

    def test_an_unreadable_install_stops_selection(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            xcode.choose_xcode(
                [
                    install("/Applications/Xcode_27.2.app", (27, 2), "27B52", (27, 2)),
                    install(
                        "/Applications/Xcode_27.3_Release_Candidate.app",
                        None,
                        error="xcodebuild -version failed (exit 1)",
                    ),
                ],
                Path("/Applications"),
            )
        message = str(caught.exception)
        self.assertIn("could not be read", message)
        self.assertIn("xcodebuild -version failed", message)

    def test_empty_applications_directory_stops(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            xcode.choose_xcode([], Path("/Applications"))
        self.assertIn("none", str(caught.exception))

    def test_discover_dedupes_symlinks_and_records_probe_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "Xcode_27.2.app"
            developer = app / "Contents" / "Developer"
            developer.mkdir(parents=True)
            (root / "Xcode.app").symlink_to(app, target_is_directory=True)
            broken = root / "Xcode_broken.app"
            broken.symlink_to(root / "missing.app")
            calls: list[Path] = []

            def query(developer_dir: Path):
                calls.append(developer_dir)
                return (27, 2), "27B52", (27, 2)

            installs = xcode.discover_xcode_installs(root, query)
        self.assertEqual(calls, [developer])
        readable = [item for item in installs if item.error is None]
        self.assertEqual(len(readable), 1)
        self.assertEqual(readable[0].version, (27, 2))
        self.assertTrue(any(item.error for item in installs))

    def test_discover_requires_the_applications_directory(self) -> None:
        with self.assertRaises(RuntimeError) as caught:
            xcode.discover_xcode_installs(Path("/this/path/does/not/exist"), lambda _: ((27,), "", (27,)))
        self.assertIn("does not exist", str(caught.exception))

    def test_publish_writes_developer_dir_for_later_job_steps(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / "github.env"
            developer = Path("/Applications/Xcode_27.2.app/Contents/Developer")
            previous = os.environ.get("GITHUB_ENV")
            os.environ["GITHUB_ENV"] = str(env_file)
            try:
                xcode.publish_developer_dir(developer)
            finally:
                if previous is None:
                    os.environ.pop("GITHUB_ENV", None)
                else:
                    os.environ["GITHUB_ENV"] = previous
            self.assertEqual(os.environ["DEVELOPER_DIR"], str(developer))
            self.assertEqual(
                env_file.read_text(encoding="utf-8"),
                f"DEVELOPER_DIR={developer}\n",
            )


if __name__ == "__main__":
    unittest.main()
