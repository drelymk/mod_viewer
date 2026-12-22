"""Profile-free, read-only preview of self-contained Unreal mesh packages."""

from pathlib import Path

from app.assets.game_extract import archive_assets, archive_runtime, native, nte_direct, runtime
from core.package_mods import find_containers, read_toc
from core.package_mods.discovery import MAX_CONTAINERS

from .direct_overlay import DirectJob
from .models import CharacterPlan, DirectView, LinkPlan, PackageContainer, PackageSet


def detect(source):
    found = find_containers(source, include_disabled=True)
    return bool(found.standalone or found.containers or found.warnings)


def plan_for(source, disabled):
    found = find_containers(source, include_disabled=disabled)
    containers = [PackageContainer(path.name, path, None, True, ()) for path in found.standalone]
    owners = set()
    failure = None
    for item in found.containers:
        try:
            toc = read_toc(item.toc)
        except ValueError as error:
            failure = failure or f"{item.name}: {error}"
            continue
        packages = {path.casefold() for path in toc.files if path.lower().endswith(".uasset")}
        if not packages:
            failure = failure or f"{item.name}: The IoStore index lists no .uasset packages."
            continue
        if owners.intersection(packages):
            raise ValueError("Several containers replace the same Unreal package.")
        owners.update(packages)
        containers.append(PackageContainer(item.name, item.toc, item.cas, True, tuple(sorted(packages))))
    if not containers:
        if failure:
            raise ValueError(failure)
        for warning in found.warnings:
            if warning["code"] in ("missing_ucas", "missing_utoc"):
                extension = warning["code"].split("_")[1]
                raise ValueError(f"{warning['name']}: Missing matching .{extension} file.")
        if found.disabled:
            raise ValueError("All Unreal package containers are disabled.")
    if not 0 < len(containers) <= MAX_CONTAINERS:
        raise ValueError("Choose a folder with enabled Unreal mod containers.")
    # The mounted reader proves the choices before a requested package can be opened.
    return LinkPlan("unknown", "UNREAL", PackageSet(tuple(containers), found.warnings), ())


class Client(archive_runtime.BaseArchiveClient):
    keep_session_on_request_error = True

    def __init__(self, root, files, work, cancel):
        self.executable = runtime.ensure_runtime(cancel)
        self.root, self.work, self.cancel = root, work, cancel
        self.serial, self.process = 0, None
        self.files = files
        self.static = set()

    def command(self):
        return [str(self.executable), "--game", "archive", "--root", str(self.root), "--work", str(self.work)]

    def discover(self, engine):
        self.call("standalone", files=self.files, engine=engine)
        root = runtime.VIRTUAL_PREFIX.rstrip("/")
        skeletal = self.search("", "SkeletalMesh", root)
        self.static = set(self.search("", "StaticMesh", root))
        return sorted(set(skeletal) | self.static)

    def preview_mesh(self, package, *, materials=()):
        if package not in self.static:
            return super().preview_mesh(package, materials=materials)
        file = self.export("mesh", package, self.work / "static")[0]
        return dict(native.read_mesh(file, normals=True, static=True), static=True)


def open_mod(source, containers, work, cancel, engine, soft_references=True):
    files = archive_runtime.validate_overlay(containers)
    client = Client(Path(source["path"]), files, work, cancel)
    try:
        client.call("standalone", files=files, engine=engine, mappings=source.get("mappings"),
                    readContainerSoftReferences=soft_references)
        return client
    except BaseException:
        client.close()
        raise


class Preview:
    def __init__(self, source):
        self.root = Path(source.root).resolve()

    def open_client(self, source, containers, work, cancel):
        paths = [item.toc.resolve(strict=True) for item in containers]
        if any(not path.is_relative_to(self.root) for path in paths):
            raise ValueError("The Unreal container is outside the selected folder.")
        return Client(self.root, list(map(str, paths)), work, cancel)

    def direct(self, client, plan, character, job):
        iostore = [item for item in plan.package_set.containers if item.cas]
        # UE4.26 cooked skeletal LODs can fail under the latest UE4 reader.
        engines = (("ue5", "ue54", "GAME_UE4_26", "ue4") if iostore
                   else ("ue4", "ue5", "ue54", "GAME_UE4_26"))
        for engine in engines:
            runtime.check_cancelled(job.cancel)
            try:
                packages = client.discover(engine)
                choices = tuple(CharacterPlan(package, True, None) for package in packages)
                # An export table can be readable even when the mesh uses a different serialization.
                # Retry only before publication. Never turn a requested package into a filesystem path.
                for chosen in choices:
                    if character is not None and chosen.id != character:
                        continue
                    state = archive_assets.AssetState(client, chosen.id, job.cancel, None, "BaseColor", None)
                    nte_direct.publish(state, plan, chosen, choices, [chosen.id], job, standalone=True)
                    return
            except runtime.ExtractionCancelled:
                raise
            except ValueError:
                if job.ready.is_set():
                    raise
            client.close()
        raise ValueError("No readable Unreal mesh for this selection. The mod may require base game archives, "
                         "mappings or a different engine version.")

    def build(self, plan, character, cancel):
        job = DirectJob.start(cancel, None, self, None, plan.package_set.containers, plan, character)
        scene = job.snapshot()
        return DirectView(scene.character, scene.characters, job)
