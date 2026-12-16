"""Wuthering Waves adapter for the shared extraction registry."""

from . import game_index, native, pipeline, runtime, skin_reuse, wuwa_layout


EXTRACTION = runtime.EXTRACTION
validate_folder = runtime.find_paks
index_status = game_index.status
remove_index = game_index.remove
capture = native.capture


def build(client, root, record, output, query, progress, cancel, index=None):
    """Extract a mesh; an outfit reads the extracted original's clips in place (see ``skin_reuse``)."""
    return pipeline.build(client, root, record, output, query, progress, cancel, index, layout=wuwa_layout.LAYOUT,
                          originals=lambda: skin_reuse.indexed_assets(root, EXTRACTION))


def build_index(client, folder, progress, cancel):
    return game_index.build(client, folder, progress, cancel, game_index.shared_roots())


def ensure_index(client, folder, progress, cancel):
    return game_index.ensure(client, folder, progress, cancel, roots=game_index.shared_roots())


def open_client(folder, work, cancel):
    return runtime.Client(runtime.ensure_runtime(cancel), folder, work, cancel)
