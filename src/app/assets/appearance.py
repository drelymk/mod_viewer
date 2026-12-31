"""Project only independently proven, bounded settings into the shared material graph."""


def resolve(effects, parent, face, switches, scalars, vectors, maps, previews, file):
    models = effects.get("appearance", {})

    def scalar(name, low=0, high=1, default=None):
        value = scalars.get(name, default)
        return value if type(value) in (int, float) and low <= value <= high else None

    def rgb(name, default=None):
        if name not in vectors:
            return default
        color = vectors[name]
        if isinstance(color, dict):
            values = [color.get(c) for c in "RGB"]
            if all(type(v) in (int, float) and 0 <= v <= 1 for v in values):
                return values
        return None

    def publish(model, slots=(), **values):
        if None in values.values():
            return
        settings = {k: v for k, v in models[model].items() if k not in ("body", "caster") and not k.endswith("switch")}
        for slot in slots:
            binding = effects["auxiliary_textures"][slot]
            path = file(slot, binding["parameter"])
            if not path:
                return
            maps[slot] = path
        settings.setdefault("uv", 0)
        previews[model] = dict(settings, slots=list(slots)) | values

    def enabled(model):
        return model in models and switches.get(models[model]["switch"]) is True

    if enabled("uv_gradient") and scalar("gradient_enabled") == 1:
        config = models["uv_gradient"]
        publish("uv_gradient", scale=scalar("gradient_scale", 0.001, 256, config["scale"]),
                process=scalar("gradient_process", -256, 256), intensity=scalar("gradient_intensity", 0.001, 16),
                saturation=scalar("gradient_saturation", 0, 2), tint=rgb("gradient_color", config["tint"]))
    if enabled("vertex_gradient"):
        publish("vertex_gradient", strength=scalar("vertex_strength", 0.001, 1), process=scalar("vertex_start", -256, 256),
                intensity=scalar("vertex_intensity", 0, 16), saturation=scalar("vertex_saturation", 0, 2))
    band = previews.get("masked_band")
    if band:
        start = scalar("band_start", 0, 0.9999)
        power = scalar("band_power", 0.001, 8)
        offset, strength = scalar("band_offset"), scalar("band_strength")
        if None not in (start, power, offset, strength):
            band.update(start=start, power=power, offset=offset * strength ** power)
    regions = models.get("material_regions")
    legacy = regions and parent == regions["body"] and enabled("material_regions")
    if palette := models.get("shadow_palette"):
        if face or band or legacy or parent == palette["body"]:
            publish("shadow_palette", tint=rgb("skin_shadow" if face else "shadow_color"),
                    saturation=scalar("shadow_saturation", 0, 2, palette["saturation"]))
    if enabled("shadow_response"):
        config = models["shadow_response"]
        alpha = switches.get(config["alpha_switch"])
        if ((parent == config["body"] or legacy) and not band and not face and type(alpha) is bool
                and scalar("shadow_by_id", default=0) == 0):
            publish("shadow_response", () if alpha else ("body_mask",), alpha=alpha,
                    threshold=scalar("shadow_process"), width=scalar("shadow_width"))
    if outline := models.get("material_outline"):
        publish("material_outline", tint=rgb("outline_color"), width=scalar("outline_width", 0, 2, outline["width"]))
    if enabled("depth_rim") and (band or not models["depth_rim"]["require_band"]):
        publish("depth_rim")
    if projection := models.get("projected_hair_shadow"):
        if band and parent == projection["caster"]:
            publish("projected_hair_shadow", role="caster")
        elif face:
            publish("projected_hair_shadow", role="receiver")
    if legacy and switches.get(regions["mask_switch"]) is True:
        gain = scalar("fabric_gain", 0, 2) if switches.get(regions["fabric_switch"]) is True else None
        tint = rgb("skin_shadow") if "shadow_palette" in previews else None
        skin = scalar("gradient_skin", 0, 16) if "uv_gradient" in previews else None
        if gain or tint or skin is not None:
            publish("material_regions", ("type_mask",))
            if "material_regions" in previews:
                if gain:
                    previews["directional_specular"] = dict(uv=0, slots=[], masked=True, u=regions["u"],
                                                            v=regions["v"], strength=gain * regions["strength"])
                if tint:
                    previews["shadow_palette"]["skin"] = tint
                if skin is not None:
                    previews["uv_gradient"]["skin"] = skin
    if (enabled("directional_specular") and not legacy
            and switches.get(models["directional_specular"]["region_switch"]) is False):
        publish("directional_specular", u=scalar("anisotropy_u", 0.001, 64), v=scalar("anisotropy_v", 0.001, 64))
    if enabled("surface_decal") and switches.get(models["surface_decal"]["rotation_switch"]) is False:
        if scalar("decal_enabled") == 1:
            publish("surface_decal", ("decal",), tint=rgb("decal_color"), threshold=scalar("decal_threshold", -1, 1),
                    x=scalar("decal_x", -64, 64), y=scalar("decal_y", -64, 64),
                    sx=scalar("decal_scale_x", 0.001, 256), sy=scalar("decal_scale_y", 0.001, 256))
