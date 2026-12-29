"""Profile-free, read-only preview of self-contained Unreal mesh packages."""

from pathlib import Path

from app.assets.game_extract import archive_assets, archive_runtime, materials, native, package_preview, runtime
from core.package_mods.discovery import MAX_CONTAINERS

from .direct_overlay import DirectJob
from .unreal_iostore import UnreadableToc, snapshot
from .models import CharacterPlan, DirectView, LinkPlan, PackageContainer, PackageSet


def detect(source):
    request = snapshot(source)
    found = request.found
    return bool(found.standalone or found.containers or found.warnings)


def plan_for(source):
    request = snapshot(source)
    found = request.found
    containers = [PackageContainer(path.name, path, None, path.suffix.lower() == ".pak", (), snapshot=request.stamps[path])
                  for path in found.standalone]
    owners = set()
    failure = None
    for item in found.containers:
        try:
            toc = request.read(item)
        except UnreadableToc as error:
            failure = failure or f"{item.name}: {error}"
            continue
        packages = {path.casefold() for path in toc.files if path.lower().endswith(".uasset")}
        if not packages:
            failure = failure or f"{item.name}: The IoStore index lists no .uasset packages."
            continue
        if owners.intersection(packages):
            raise ValueError("Several containers replace the same Unreal package.")
        owners.update(packages)
        containers.append(PackageContainer(item.name, item.toc, item.cas, item.enabled, tuple(sorted(packages)),
                                           snapshot=request.stamps[item.toc]))
    if not containers:
        if failure:
            raise ValueError(failure)
        for warning in found.warnings:
            if warning["code"] in ("missing_ucas", "missing_utoc"):
                extension = warning["code"].split("_")[1]
                raise ValueError(f"{warning['name']}: Missing matching .{extension} file.")
    if not 0 < len(containers) <= MAX_CONTAINERS:
        raise ValueError("Choose a folder with Unreal mod containers.")
    # The mounted reader proves the choices before a requested package can be opened.
    return LinkPlan("unknown", "UNREAL", PackageSet(tuple(containers), found.warnings), ())


class Client(archive_runtime.PackageClient):
    def discover(self, engine):
        self.mount(engine)
        root = runtime.VIRTUAL_PREFIX.rstrip("/")
        skeletal = self.search("", "SkeletalMesh", root)
        self.static = set(self.search("", "StaticMesh", root))
        return sorted(set(skeletal) | self.static)

    def preview_mesh(self, package, *, limits, materials=()):
        if package not in self.static:
            return super().preview_mesh(package, limits=limits, materials=materials)
        file = self.export("mesh", package, self.work / "static")[0]
        return dict(native.read_mesh(file, normals=True, static=True), static=True)


class StandaloneAssets(archive_assets.AssetState):
    """Resolve explicit material inputs with their full package and export identities."""

    def __init__(self, client, character, cancel):
        super().__init__(client, character, cancel, None, "BaseColor", None)
        self.normal_parameter = {"basenormal", "normalmap", "baked normalmap"}

    def diffuse(self, material, facts):
        name = materials.parameter_name(facts["params"], self.base_color)
        self.selected[material] = name
        return facts["params"].get(name)

    def normal_key(self, material):
        if not material:
            return None
        facts = self.reader.facts(material)
        names = [key for key in facts["params"] if key.casefold() in self.normal_parameter]
        if len(names) != 1:
            return None
        name = names[0]
        return facts["params"][name], archive_assets._reference(facts, name)


class Preview:
    def __init__(self, source):
        self.root = Path(source.root).resolve()

    def open_client(self, source, containers, work, cancel):
        paths = [item.toc.resolve(strict=True) for item in containers]
        if any(not path.is_relative_to(self.root) for path in paths):
            raise ValueError("The Unreal container is outside the selected folder.")
        if any(path.name.lower().endswith(".pak.disabled") for path in paths):
            # The native reader requires .pak filenames and one common root for the entire mount.
            root = work / "containers"
            staged = []
            for number, (item, path) in enumerate(zip(containers, paths)):
                directory = root / str(number)
                directory.mkdir(parents=True)
                target = directory / (f"mod{number}.utoc" if item.cas else f"mod{number}.pak")
                self._copy(path, target, cancel)
                if item.cas:
                    self._copy(item.cas.resolve(strict=True), target.with_suffix(".ucas"), cancel)
                staged.append(str(target))
            return Client(root, staged, work, cancel)
        return Client(self.root, list(map(str, paths)), work, cancel)

    def _copy(self, path, target, cancel):
        if not path.is_relative_to(self.root):
            raise ValueError("The Unreal container is outside the selected folder.")
        with path.open("rb") as source, target.open("xb") as output:
            while chunk := source.read(1024 * 1024):
                runtime.check_cancelled(cancel)
                output.write(chunk)

    def direct(self, client, plan, character, job):
        iostore = any(item.cas for item in plan.package_set.containers)
        # UE4.26 cooked skeletal LODs can fail under the latest UE4 reader.
        engines = (("ue5", "ue54", "GAME_UE4_26", "ue4") if iostore
                   else ("ue4", "ue5", "ue54", "GAME_UE4_26"))
        for engine in engines:
            runtime.check_cancelled(job.cancel)
            try:
                packages = client.discover(engine)
            except runtime.ExtractionCancelled:
                raise
            except ValueError:
                client.close()
                continue
            choices = tuple(CharacterPlan(package, True, None) for package in packages)
            # An export table can be readable even when a mesh uses another serialization.
            for chosen in choices:
                if character is not None and chosen.id != character:
                    continue
                runtime.check_cancelled(job.cancel)
                state = StandaloneAssets(client, chosen.id, job.cancel)
                try:
                    package_preview.publish(state, plan, chosen, choices, [chosen.id], job, standalone=True)
                    return
                except runtime.ExtractionCancelled:
                    raise
                except (ValueError, OSError):
                    if job.ready.is_set():
                        raise
            client.close()
        raise ValueError("No readable Unreal mesh for this selection. The mod may require base game archives, "
                         "mappings or a different engine version.")

    def build(self, plan, character, cancel):
        job = DirectJob.start(cancel, None, self, None, plan.package_set.containers, plan, character)
        scene = job.snapshot()
        return DirectView(scene.character, scene.characters, job)
