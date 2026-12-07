"""A88 benchmark receipts must never invent queue wait, percentiles or pixel success."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import qa_monthly_preview_a88_compare as matrix


class A88ComparisonTests(unittest.TestCase):
    def test_three_samples_report_only_min_median_max(self):
        values = {"samples_ms": [10.0, 9.0, 11.0],
                  "n": 3, "min_ms": 9.0, "median_ms": 10.0, "max_ms": 11.0}
        self.assertEqual(matrix._samples(values), 10.0)
        with self.assertRaises(AssertionError):
            matrix._samples({**values, "p95_ms": 10.9})
        with self.assertRaises(AssertionError):
            matrix._samples({**values, "n": 99})
        with self.assertRaises(AssertionError):
            matrix._samples({**values, "median_ms": 9.0})

    def test_cgroup_oom_or_wrong_limit_must_fail(self):
        receipt = {"environment": {"memory_limit_bytes": 512 * 1024 ** 2,
                                   "cpu_quota": 0.5},
                   "memory_events_delta": {"oom": 0, "oom_kill": 0},
                   "peak_process_rss_bytes": 100,
                   "cgroup_peak_bytes": 200,
                   "elapsed_seconds": 1,
                   "python_process_cpu_seconds": 0.1,
                   "child_office_cpu_seconds": 0.2}
        self.assertEqual(matrix._resource(receipt, 512 * 1024 ** 2, .5)["cgroup_peak_bytes"], 200)
        with self.assertRaises(AssertionError):
            matrix._resource(receipt, 1024 ** 3, 1.0)
        with self.assertRaises(AssertionError):
            matrix._resource({**receipt, "memory_events_delta": {"oom": 1, "oom_kill": 0}},
                             512 * 1024 ** 2, .5)

    def _backend_receipts(self, root, larger_source_bytes, larger_thumb="b" * 64):
        def samples():
            return {"samples_ms": [10.0, 9.0, 11.0], "n": 3,
                    "min_ms": 9.0, "median_ms": 10.0, "max_ms": 11.0}

        def case(name, source_bytes, thumb):
            return {"workload": name, "fixture_sha256": "c" * 64,
                    "source_bytes": source_bytes,
                    "preservation": {"source_pages_or_items": 96,
                                     "first_thumbnail": {"hash": thumb},
                                     "first_middle_last_thumbnail_geometry_and_hash": [
                                         {"hash": thumb}]},
                    "samples": {"cold_total": samples(), "warm_total": samples()}}

        def receipt(part, memory, cpu, source_bytes, thumb):
            data = {"part": part,
                    "environment": {"memory_limit_bytes": memory, "cpu_quota": cpu},
                    "memory_events_delta": {"oom": 0, "oom_kill": 0},
                    "peak_process_rss_bytes": 100, "cgroup_peak_bytes": 200,
                    "elapsed_seconds": 1, "python_process_cpu_seconds": 0.1,
                    "child_office_cpu_seconds": 0.2}
            if part == "sources":
                data["sources"] = [case(name, source_bytes, thumb) for name in
                                   ("pdf-representative-24", "pdf-bounded-large-96",
                                    "docx-bounded-large-8image")]
                data["concurrent_visitor_sources"] = {
                    name: {"runs": [[{"owner": "a"}, {"owner": "b"}]] * 3,
                           "cold": samples(), "warm": samples(),
                           "source_sha256": "d" * 64}
                    for name in ("pdf-24-page", "pdf-96-page")}
            else:
                run = {"native_assemblies": 3,
                       "samples": [{"total_seconds": 1.0}] * 3,
                       "native_docx_package_sha256": "e" * 64}
                data["native_section"] = {
                    "source_docx_bytes": 12345,
                    "output_equivalence": {"raster": "same"},
                    "runs": {"uncached_control": run,
                             "owner_scoped_reuse": {**run, "native_assemblies": 1}},
                    "two_visitor_native": {"runs": [
                        [{"owner": "a", "status": "decoded",
                          "first_response_seconds": 0.1},
                         {"owner": "b", "status": "busy",
                          "first_response_seconds": 0.2}] for _ in range(3)]}}
            return data

        for capacity, memory, cpu, source_bytes, thumb in (
                ("capped", 512 * 1024 ** 2, 0.5, 40607, "b" * 64),
                ("larger", 1024 ** 3, 1.0, larger_source_bytes, larger_thumb)):
            folder = Path(root) / capacity
            folder.mkdir(parents=True)
            for part in ("sources", "native"):
                (folder / f"backend-{part}.json").write_text(json.dumps(
                    receipt(part, memory, cpu, source_bytes, thumb)))

    def test_backend_tolerates_regenerated_fixture_byte_length_drift(self):
        # Each run regenerates its fixtures; PyMuPDF's random trailer /ID
        # occasionally shifts the byte length by a byte. The rendered
        # source (pages + thumbnail hashes) is the identity proof.
        with TemporaryDirectory() as root:
            self._backend_receipts(root, larger_source_bytes=40606)
            out = matrix.backend(Path(root))
            self.assertTrue(out["exact_checks"]["same_rendered_source"])
            self.assertEqual(
                out["results"]["capped"]["source_cases"]["pdf-bounded-large-96"]["source_bytes"],
                40607)
            self.assertEqual(
                out["results"]["larger"]["source_cases"]["pdf-bounded-large-96"]["source_bytes"],
                40606)

    def test_backend_still_refuses_a_different_rendered_source(self):
        with TemporaryDirectory() as root:
            self._backend_receipts(root, larger_source_bytes=40606,
                                   larger_thumb="f" * 64)
            with self.assertRaisesRegex(AssertionError, "Different rendered source"):
                matrix.backend(Path(root))

    def test_decoded_browser_image_required_for_each_of_three_runs(self):
        good_image = {"width": 300, "height": 400, "decoded_png_sha256": "a" * 64}
        one = {
            "first_section_image": good_image,
            "thumbnail": good_image,
            "latest_section_image": good_image,
            "preview_generation_changed": True,
            "manual_edit_retained": True,
            "fresh_report_press_to_decoded_section_seconds": 2.,
            "native_upload_to_requested_decoded_thumbnail_seconds": 3.,
            "edit_commit_to_current_section_seconds": 1.,
            "edit_input_to_durable_seconds": 0.5,
            "edit_input_to_current_seconds": 1.5,
            "large_file": {
                "pages": 48,
                "bytes": 16 * 1024 * 1024,
                "upload_to_page1_decoded_thumbnail_seconds": 4.,
                "upload_to_page40_decoded_thumbnail_seconds": 9.,
                "page1_thumbnail": good_image,
                "page40_thumbnail": good_image,
            },
        }
        data = {"engines": {key: [{**one}, {**one}, {**one}]
                            for key in ("chromium", "webkit")}}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for case in ("capped", "larger"):
                (root / f"browser-{case}.json").write_text(json.dumps(data))
            result = matrix.browser(root)
            self.assertEqual(result["engines"]["chromium"]["capped"][
                "fresh_report_press_to_decoded_section_seconds"]["n"], 3)
            self.assertEqual(result["engines"]["chromium"]["capped"][
                "large_file_upload_to_page40_decoded_thumbnail_seconds"]["median_seconds"], 9.)
            self.assertEqual(result["engines"]["webkit"]["larger"][
                "edit_input_to_current_seconds"]["median_seconds"], 1.5)
            # A receipt missing the larger-file variant is not evidence.
            del data["engines"]["webkit"][0]["large_file"]
            (root / "browser-larger.json").write_text(json.dumps(data))
            with self.assertRaises((AssertionError, KeyError)):
                matrix.browser(root)
            data["engines"]["webkit"][0]["large_file"] = one["large_file"]
            data["engines"]["chromium"][1]["thumbnail"] = {"width": 0, "height": 400,
                                                            "decoded_png_sha256": "a" * 64}
            (root / "browser-larger.json").write_text(json.dumps(data))
            with self.assertRaises(AssertionError):
                matrix.browser(root)
            data["engines"]["chromium"] = [{**one}, {**one}]
            (root / "browser-larger.json").write_text(json.dumps(data))
            with self.assertRaises(AssertionError):
                matrix.browser(root)


if __name__ == "__main__":
    unittest.main()
