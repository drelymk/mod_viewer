"""Publish one direct package job without creating an Asset or exposing its helper."""

from copy import deepcopy
import uuid

from app.runtime import server


class DirectPreview:
    """Owned by PackageModPreview. All calls are serialized by its generation lock."""

    def __init__(self, asset_preview, generation, job, warnings):
        self.session = uuid.uuid4().hex
        self.job = job
        self.asset_preview = asset_preview
        self.generation = generation
        self.warnings = warnings
        self.publication = server.begin_texture_publication()
        self.geometry_url = None
        self._rig = None
        self._rig_token = None
        self._skinned = []
        self._revision = 0
        self._textures = {}
        self._bindings = {}
        self._maps = {role: {} for role in ("normal_map", "material_map", "emission_map")}
        self._loaded = 0

    def close(self):
        self.job.cancel.set()
        server.release_texture_publication(self.publication)
        if self.geometry_url:
            server.release_geometry(self.geometry_url)

    def status(self, revision, scene=None):
        scene = scene or self.job.snapshot()
        if revision == scene.revision == self._revision:
            return {"unchanged": True}
        for path, data, keys, role in scene.textures[self._loaded:]:
            logical = path + ".dds"
            url = self.publication.register_dds_bytes(logical, data)
            if url:
                key = role + "::" + logical
                self._textures[key] = url
                bindings = self._bindings if role == "diffuse" else self._maps[role]
                bindings.update(dict.fromkeys(keys, key))
            else:
                self.warnings.append({"code": "texture_error", "message": "Unsupported DDS texture."})
            self._loaded += 1
        if scene.rig is not None and self._rig is not scene.rig:
            self._rig_token, self._skinned = self.asset_preview.install_direct_rig(self.generation, scene.rig)
            self._rig = scene.rig
        self._revision = scene.revision
        warnings = [*self.warnings, *scene.warnings, *(scene.rig or {}).get("warnings", ())]
        return dict(session=self.session, revision=scene.revision, done=scene.done,
                    rig_complete=scene.done, textures_complete=scene.textures_complete or scene.done,
                    rig_session=self._rig_token, skinned=self._skinned,
                    bindings=dict(self._bindings), textures=dict(self._textures),
                    normal_bindings=dict(self._maps["normal_map"]), material_bindings=dict(self._maps["material_map"]),
                    emission_bindings=dict(self._maps["emission_map"]),
                    warnings=[{"character": scene.character.id, **w} for w in warnings])

    def publish(self, plan):
        scene = self.job.snapshot()
        status = self.status(0, scene)
        meshes = deepcopy(scene.meshes)
        pools = {}
        for name, key in status["bindings"].items():
            label = key.rsplit("/", 1)[-1]
            pools[key] = [dict(tex_key=key, file=label, label=label[:-4])]
            meshes[name].update(tex_key=key, texture_pool_id=key, texture_pending=False)
        for role, bindings in self._maps.items():
            for name, key in bindings.items():
                meshes[name][role + "_key"] = key
        for name in self._skinned:
            meshes[name]["skinning_available"] = True
        if scene.done:
            for mesh in meshes.values():
                mesh["texture_pending"] = False
        payload = {
            "meshes": meshes, "textures": status["textures"], "texture_pools": pools,
            "controls": {"toggles": {}, "menu": {}, "present": {"target_inis": [], "item": None}},
            "state": {"rules": [], "defaults": {}}, "health": None, "asset_resolution": None,
            "metadata": {
                "source_kind": "game_package", "source_read_only": True, "mesh_names": {},
                "game": {"id": plan.game, "runtime": "asset", "texture_api": plan.asset_type.lower(),
                         "confidence": "unknown" if plan.game == "unknown" else "authoritative"},
                "asset": {"type": plan.asset_type, "rig_session": self._rig_token},
                "material_profiles": deepcopy(scene.profiles),
            },
        }
        server.publish_payload_geometry(payload, scene.geometry)
        self.geometry_url = payload["geometry"]["url"]
        self.publication.commit()
        return payload, status
