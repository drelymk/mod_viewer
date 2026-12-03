"""Zenless Zone Zero adapter using the shared extraction jobs and installer."""

from functools import partial

from . import unity_native, unity_runtime, zzz_index, zzz_pipeline, zzz_runtime

EXTRACTION = zzz_runtime.EXTRACTION
requires_index = True

validate_folder = zzz_runtime.validate_folder
index_status = zzz_index.status
remove_index = zzz_index.remove
build_index = zzz_index.build
ensure_index = zzz_index.ensure
capture = partial(unity_native.capture, extraction=EXTRACTION)
build = zzz_pipeline.build


def open_client(folder, work, cancel):
    return zzz_runtime.Client(unity_runtime.ensure_runtime(cancel), folder, work, cancel)
