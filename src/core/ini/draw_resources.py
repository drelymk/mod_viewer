"""Resolution of authored geometry resources into file-backed buffers."""

from dataclasses import dataclass, field
import re

from ..geometry.buffers import POSITION_STRIDE, _res_get
from ..geometry.vertex_attributes import VertexAttributeSource
from .draw_scan import (_reachable_execution_sections, _run_target_name)
from .sections import ResourceTable
from .command_phases import parse_command_line, phase_commands
from .pool_skin import POOL_VERTEX_STRIDE, pool_name


@dataclass
class VertexBindingIndex:
    """Reverse references between authored vertex bindings and INI scopes.

    This is deliberately smaller than an execution graph.  The draw scanner
    already captures effective per-draw state; this index only retains enough
    authored scope information to answer which vertex resources were bound
    alongside a resolved Position resource.
    """

    sections: dict
    section_lookup: dict
    section_bindings: dict
    section_binding_conditionals: dict
    section_draw_bindings: dict
    section_runs: dict
    resource_consumers: dict
    resource_copy_sources: dict
    resource_copy_neighbors: dict
    _position_roots_cache: dict = field(default_factory=dict, init=False,
                                        repr=False)
    _scope_sections_cache: dict = field(default_factory=dict, init=False,
                                        repr=False)

    def _resource_connected(self, start, target):
        """Return whether explicit authored resource edges connect two names."""
        if not start or not target:
            return False
        target_key = str(target).casefold()
        pending = [str(start)]
        visited = set()
        while pending:
            current = pending.pop()
            current_key = current.casefold()
            if current_key in visited:
                continue
            visited.add(current_key)
            if current_key == target_key:
                return True
            pending.extend(self.resource_copy_neighbors.get(current_key, ()))
        return False

    def _scope_sections(self, root):
        cached = self._scope_sections_cache.get(root)
        if cached is not None:
            return cached
        if root not in self.sections:
            result = (root,)
        else:
            result = _reachable_execution_sections(
                self.sections, root, self.section_lookup)
        self._scope_sections_cache[root] = result
        return result

    def _position_roots(self, position_resource):
        key = str(position_resource).casefold()
        cached = self._position_roots_cache.get(key)
        if cached is not None:
            return cached
        roots = set()
        for bound_resource, consumers in self.resource_consumers.items():
            if self._resource_connected(bound_resource, position_resource):
                roots.update(
                    consumer for consumer in consumers
                    if str(consumer).lower().startswith("textureoverride"))
        self._position_roots_cache[key] = roots
        return roots

    def provenance_for_position(self, position_resource, *, root_section=None,
                                current_bindings=None):
        """Return co-bound resources and their authored provenance sections."""
        bindings, provenance_sections = self.provenance_bindings_for_position(
            position_resource, root_section=root_section,
            current_bindings=current_bindings)
        return {resource for _slot, resource in bindings}, provenance_sections

    def provenance_bindings_for_position(
            self, position_resource, *, root_section=None,
            current_bindings=None):
        """Return co-bound ``(slot, resource)`` pairs with provenance."""
        if not position_resource:
            return [], set()

        roots = self._position_roots(position_resource)

        candidates = []
        provenance_sections = set()
        for root in roots:
            if self.section_binding_conditionals.get(root, False):
                # A conditional binding anywhere in a TextureOverride's
                # execution closure makes the complete root unsafe as static
                # provenance evidence.
                continue
            if root != root_section and root in self.section_draw_bindings:
                # A different draw root has its own execution state. Its
                # command-list closure must not leak into this draw's
                # provenance candidates.
                continue
            for section_name in self._scope_sections(root):
                # A draw-producing root contains multiple execution snapshots.
                # Unless it is the exact target draw, those snapshots are not
                # safe provenance evidence because their conditions and order
                # may not match the target draw.
                if (section_name != root_section
                        and section_name in self.section_draw_bindings):
                    continue
                if self.section_binding_conditionals.get(section_name, False):
                    continue
                if (section_name == root
                        and section_name in self.section_draw_bindings):
                    if section_name == root_section and current_bindings is not None:
                        scopes = (current_bindings,)
                    else:
                        scopes = self.section_draw_bindings[section_name]
                else:
                    scopes = (self.section_bindings.get(section_name, {}),)
                for bindings in scopes:
                    for slot, resource in bindings.items():
                        if not resource:
                            continue
                        if self._resource_connected(resource, position_resource):
                            continue
                        candidates.append((slot, resource))
                        provenance_sections.add(section_name)
        return candidates, provenance_sections


def _ib_res_to_component(ib_res):
    value = re.sub(r"^Resource", "", ib_res or "", flags=re.I)
    value = re.sub(r"IB$", "", value, flags=re.I)
    return re.sub(r"[A-Z]$", "", value)


def _ib_index_size(fmt):
    """Bytes per index -- 3DMigoto index buffers are R16_UINT or R32_UINT."""
    return 2 if "R16" in (fmt or "").upper() else 4


def _extract_hash(name):
    """Return an 8-hex hash in a resource or section name, if present."""
    match = re.search(r"_([0-9a-f]{8})_", name, re.I)
    if match:
        return match.group(1).lower()
    match = re.search(r"[0-9a-f]{8}", name, re.I)
    return match.group(0).lower() if match else None


def _collect_resource_copy_sources(sections, resources, skin_blends=None):
    """Resolve explicit resource copy and reference edges.

    ``skin_blends``, when given, receives the 32-byte Blend inputs of each
    resource that a skinning dispatch's copied-back UAV writes.
    """
    resources = ResourceTable.normalize(resources)
    resource_copy_sources = {}
    resource_assignment_re = re.compile(
        r"^\s*(Resource\S+)\s*=\s*(?:copy(?:\s+(?:ref|reference))?|"
        r"ref(?:erence)?)\s+"
        r"(Resource\S+)\s*$", re.I)
    for lines in sections.values():
        commands = tuple(parse_command_line(raw) for raw in lines)
        ordered = (command for phase in ("pre", "post")
                   for command in phase_commands(commands, phase))
        for command in ordered:
            match = resource_assignment_re.match(command.text)
            if not match:
                continue
            destination, source_resource = match.groups()
            if destination.lower() == source_resource.lower():
                continue
            sources = resource_copy_sources.setdefault(destination.lower(), [])
            if all(existing.lower() != source_resource.lower()
                   for existing in sources):
                sources.append(source_resource)

    cs_read_re = re.compile(
        r"^\s*cs-t([12])\s*=\s*(?:(?:ref(?:erence)?|copy)\s+)?(\S+)\s*$",
        re.I)
    cs_write_re = re.compile(
        r"^\s*cs-u0\s*=\s*(?:ref(?:erence)?\s+)?(\S+)\s*$", re.I)
    cs_u_copy_re = re.compile(
        r"^\s*cs-u(\d+)\s*=\s*copy\s+(Resource\S+)\s*$", re.I)
    cs_u_null_re = re.compile(r"^\s*cs-u(\d+)\s*=\s*null\s*$", re.I)
    resource_u_ref_re = re.compile(
        r"^\s*(Resource\S+)\s*=\s*(?:ref(?:erence)?|copy)\s+cs-u(\d+)\s*$",
        re.I)

    def add_unique(mapping, destination, candidates):
        candidates = [candidate for candidate in candidates
                      if candidate.lower() != destination.lower()]
        if not candidates:
            return
        known = mapping.setdefault(destination.lower(), [])
        for candidate in candidates:
            if all(existing.lower() != candidate.lower() for existing in known):
                known.append(candidate)

    def skin_dispatch():
        """File-backed Position and 32-byte Blend inputs of a skinning dispatch."""
        blends = [blend for blend in cs_inputs.get("2", ())
                  if _res_get(resources, blend).get("stride") == 32]
        positions = [position for position in cs_inputs.get("1", ())
                     if _res_get(resources, position).get("filename")] if blends else []
        if not positions:
            return [], []
        return positions, [blend for blend in blends
                           if _res_get(resources, blend).get("filename")]

    for lines in sections.values():
        # Each compute input slot keeps its ordered alternatives: a guarded
        # binding adds one, an unconditional binding replaces them all.
        cs_inputs = {}
        cs_u_sources = {}
        cs_u_skin = {}
        depth = 0
        commands = tuple(parse_command_line(raw) for raw in lines)
        ordered = (command for phase in ("pre", "post")
                   for command in phase_commands(commands, phase))
        for command in ordered:
            line = command.text
            keyword = line.split(None, 1)[0].lower() if line.strip() else ""
            if keyword == "if":
                depth += 1
                continue
            if keyword == "endif":
                depth = max(0, depth - 1)
                continue
            match = cs_read_re.match(line)
            if match:
                slot, resource_name = match.groups()
                if resource_name.lower() == "null":
                    if not depth:
                        cs_inputs.pop(slot, None)
                elif not depth:
                    cs_inputs[slot] = [resource_name]
                elif all(existing.lower() != resource_name.lower()
                         for existing in cs_inputs.get(slot, ())):
                    cs_inputs.setdefault(slot, []).append(resource_name)
                continue
            match = cs_u_copy_re.match(line)
            if match:
                slot, resource_name = match.groups()
                cs_u_sources[slot] = resource_name
                # A UAV filled by copy is a scratch output: the skinned result
                # reaches a resource only through a later copy back.
                cs_u_skin[slot] = skin_dispatch() if slot == "0" else ([], [])
                continue
            match = cs_u_null_re.match(line)
            if match:
                cs_u_sources.pop(match.group(1), None)
                cs_u_skin.pop(match.group(1), None)
                continue
            match = resource_u_ref_re.match(line)
            if match:
                destination, slot = match.groups()
                copy_source = cs_u_sources.get(slot)
                positions, blends = cs_u_skin.get(slot, ([], []))
                add_unique(resource_copy_sources, destination, [
                    *positions, *([copy_source] if copy_source else ())])
                if skin_blends is not None:
                    add_unique(skin_blends, destination, blends)
                continue
            match = cs_write_re.match(line)
            if not match or match.group(1).lower() == "null":
                continue
            add_unique(resource_copy_sources, match.group(1), skin_dispatch()[0])
    return resource_copy_sources


def _collect_resource_descriptor_sources(sections):
    """Collect descriptor-only copies without making them data edges."""
    descriptor_sources = {}
    assignment_re = re.compile(
        r"^\s*(Resource\S+)\s*=\s*copy_desc(?:ription)?\s+"
        r"(Resource\S+)\s*$",
        re.I)
    for lines in sections.values():
        for raw in lines:
            match = assignment_re.match(parse_command_line(raw).text)
            if not match:
                continue
            destination, source = match.groups()
            if destination.lower() == source.lower():
                continue
            sources = descriptor_sources.setdefault(destination.lower(), [])
            if all(existing.lower() != source.lower() for existing in sources):
                sources.append(source)
    return descriptor_sources


def _resolve_normal_source(effective_vertex_resources, resources,
                           position_file, position_stride,
                           resolve_vertex_info=None):
    """Recognize a supported authored-normal layout from effective bindings."""
    effective_vertex_resources = effective_vertex_resources or {}
    vector_resource = effective_vertex_resources.get(1)
    if vector_resource:
        vector_info = (resolve_vertex_info(vector_resource)
                       if resolve_vertex_info is not None
                       else _res_get(resources, vector_resource))
        vector_format = str(vector_info.get("format") or "").upper()
        if (vector_info.get("filename")
                and vector_info.get("stride") == 8
                and vector_format == "DXGI_FORMAT_R8G8B8A8_SNORM"):
            return VertexAttributeSource(
                file=vector_info["filename"], stride=8, offset=4,
                encoding="snorm8x3")

    if position_file and position_stride == POSITION_STRIDE:
        return VertexAttributeSource(
            file=position_file, stride=40, offset=12, encoding="f32x3")
    return None


def _build_vertex_binding_index(section_info, sections,
                                resource_copy_sources):
    """Build the small reverse index used by skinning provenance lookup."""
    section_lookup = {str(name).lower(): name for name in sections}
    section_bindings = {}
    section_binding_conditionals = {}
    section_draw_bindings = {}
    section_runs = {}
    resource_consumers = {}
    resource_copy_neighbors = {}
    for destination, sources in resource_copy_sources.items():
        destination_key = str(destination).casefold()
        for source in sources:
            source_key = str(source).casefold()
            resource_copy_neighbors.setdefault(destination_key, set()).add(
                source)
            resource_copy_neighbors.setdefault(source_key, set()).add(
                destination)

    for name, info in section_info.items():
        bindings = dict(info.get("vertex_resources_at_end") or {})
        section_bindings[name] = bindings
        section_binding_conditionals[name] = bool(
            info.get("vertex_bindings_conditional"))
        draw_bindings = [
            dict(draw.vertex_resources)
            for draw in info.get("draws", ())
        ]
        if draw_bindings:
            section_draw_bindings[name] = draw_bindings
        for resource in bindings.values():
            if resource:
                resource_consumers.setdefault(
                    str(resource).casefold(), set()).add(name)
        for snapshot in draw_bindings:
            for resource in snapshot.values():
                if resource:
                    resource_consumers.setdefault(
                        str(resource).casefold(), set()).add(name)

        runs = []
        for raw in sections.get(name, ()):
            target_name = _run_target_name(raw, section_lookup)
            if target_name and target_name not in runs:
                runs.append(target_name)
        section_runs[name] = tuple(runs)

    return VertexBindingIndex(
        sections=sections,
        section_lookup=section_lookup,
        section_bindings=section_bindings,
        section_binding_conditionals=section_binding_conditionals,
        section_draw_bindings=section_draw_bindings,
        section_runs=section_runs,
        resource_consumers=resource_consumers,
        resource_copy_sources=resource_copy_sources,
        resource_copy_neighbors=resource_copy_neighbors,
    )


def _hash_wide_overrides(section_info):
    """Yield TextureOverrides that apply to every part of their hash family."""
    for name, info in section_info.items():
        match = info.get("geometry_match_at_end")
        if (name.lower().startswith("textureoverride") and match
                and match.first_index is None and match.index_count is None):
            yield info


def _select_draw_sections(section_info, global_ib):
    """Select authored draws, sharing auto only within one INI/hash family."""
    family_auto = {}
    for info in _hash_wide_overrides(section_info):
        if info["drawindexed_auto"]:
            match = info["geometry_match_at_end"]
            family_auto[((info.get("src") or {}).get("ini_path"), match.hash)] = True

    def has_auto(info):
        match = info.get("geometry_match_at_end")
        return info["drawindexed_auto"] or (match and family_auto.get(
            ((info.get("src") or {}).get("ini_path"), match.hash), False))

    return [(name, info) for name, info in section_info.items()
            if name.lower().startswith("textureoverride")
            and (info["ib"] or global_ib)
            and (info["draws"] or (info["ib"] and has_auto(info)))]


def _component_role_candidates(base):
    """Return exact or relaxed component/role candidates for a section."""
    roles = ("Blend", "Position", "Texcoord")
    lowered = base.lower()

    candidates = []
    for role in roles:
        marker = role.lower()
        start = 0
        while True:
            index = lowered.find(marker, start)
            if index < 0:
                break
            candidates.append((base[:index], role, index))
            start = index + len(marker)
    return tuple(candidates)


def _component_roles_for_sections(section_info):
    """Choose component roles using corroborating TextureOverride sections."""
    candidates_by_name = {}
    support = {}
    for name in section_info:
        if not name.lower().startswith("textureoverride"):
            continue
        candidates = _component_role_candidates(
            name[len("TextureOverride"):])
        candidates_by_name[name] = candidates
        for component, role, _ in candidates:
            evidence = support.setdefault(component.lower(), {
                "roles": set(), "sections": set(),
            })
            evidence["roles"].add(role)
            evidence["sections"].add(name)

    result = {}
    for name, candidates in candidates_by_name.items():
        if not candidates:
            continue
        selected = max(
            candidates,
            key=lambda candidate: (
                len(support[candidate[0].lower()]["roles"]),
                len(support[candidate[0].lower()]["sections"]),
                bool(candidate[0]),
                -candidate[2],
            ),
        )
        result[name] = selected[:2]
    return result


def _resolve_component_buffers(section_info, resources, resource_copy_sources,
                               sections=None, resource_source=None, *,
                               pool_vertices=None):
    """Resolve component, hash, and WWMI global buffer bindings.

    ``pool_vertices`` maps a proven compute-skinned pool to its static position
    file and stride; the pool then resolves like that file-backed resource.
    """
    resources = ResourceTable.normalize(resources)
    vertex_info_cache = {}
    shape_copies = getattr(section_info, "shape_position_copies", {})
    shape_results = set(shape_copies)
    descriptor_sources = _collect_resource_descriptor_sources(sections or {})
    descriptor_cache = {}

    def file_available(filename):
        return resource_source.is_file(
            resource_source.resolve_resource(filename))

    def unambiguous_available_copy(copy_sources, visiting):
        """Reject competing files without guessing which copies execute."""
        pending = list(copy_sources)
        visited = set(visiting)
        available = None
        while pending:
            candidate = pending.pop()
            if candidate in visited:
                continue
            visited.add(candidate)
            candidate_file = _res_get(resources, candidate).get("filename")
            reference = resource_source.resolve_resource(candidate_file)
            if reference is None or not resource_source.is_file(reference):
                pending.extend(resource_copy_sources.get(candidate.lower(), ()))
                continue
            if available is not None and not resource_source.same_reference(
                    available, reference):
                return False
            available = reference
        return available is not None

    def resolve_descriptor_info(resource_name, visiting=None):
        if not resource_name:
            return {}
        cache_key = resource_name
        if cache_key in descriptor_cache:
            return descriptor_cache[cache_key]

        visiting = set(visiting or ())
        if cache_key in visiting:
            return {}
        visiting.add(cache_key)

        descriptor = {}
        for candidate in descriptor_sources.get(cache_key.lower(), ()):
            descriptor.update(resolve_descriptor_info(candidate, visiting))
        resource_info = _res_get(resources, resource_name)
        descriptor.update({
            key: resource_info[key]
            for key in ("format", "stride") if resource_info.get(key) is not None
        })
        descriptor_cache[cache_key] = descriptor
        return descriptor

    def resolve_vertex_info(resource_name, visiting=None):
        if not resource_name:
            return {}
        pool = pool_vertices and pool_vertices.get(pool_name(resource_name))
        if pool:
            return {"filename": pool.position_file, "stride": POOL_VERTEX_STRIDE}
        cache_key = resource_name
        if cache_key in vertex_info_cache:
            return vertex_info_cache[cache_key]

        visiting = set(visiting or ())
        if cache_key in visiting:
            return {}
        visiting.add(cache_key)
        resource_info = _res_get(resources, resource_name)
        resolved = dict(resource_info)
        filename = resource_info.get("filename")
        copy_sources = resource_copy_sources.get(cache_key.lower(), ())
        if bases := shape_copies.get(cache_key.lower()):
            copy_sources = tuple(bases) if len(bases) == 1 else ()
        missing_file = (filename and copy_sources and resource_source is not None
                        and not file_available(filename))
        if not filename or (missing_file and unambiguous_available_copy(
                copy_sources, visiting)):
            # Runtime copies can populate a resource whose initial file is absent.
            # Keep its declaration if no available authored source can replace it.
            resolved = dict(resource_info) if filename else {}
            for candidate in copy_sources:
                candidate_info = resolve_vertex_info(candidate, visiting)
                if candidate.lower() in shape_results:
                    shape_results.add(cache_key.lower())
                candidate_file = candidate_info.get("filename")
                if candidate_file and (not missing_file
                                       or file_available(candidate_file)):
                    resolved = dict(candidate_info)
                    if not filename:
                        # Decode the file using the destination's vertex view,
                        # rather than the source's compute-view stride/format.
                        if ("stride" in resource_info
                                and resolved.get("stride") != resource_info["stride"]):
                            resolved.pop("format", None)
                        resolved.update(resource_info)
                    break
        if resolved.get("filename"):
            for descriptor_source in descriptor_sources.get(cache_key.lower(), ()):
                resolved.update(resolve_descriptor_info(descriptor_source))
        vertex_info_cache[cache_key] = resolved
        return resolved

    component_positions, component_texcoords = {}, {}
    component_vertex_resources = {}
    component_blend_vertex_resources = {}
    component_animation_vertex_bindings = {}
    component_vertex_binding_history = {}
    hash_positions, hash_texcoords = {}, {}
    hash_blend_vertex_resources = {}
    component_roles = _component_roles_for_sections(section_info)

    for name, info in section_info.items():
        if not name.lower().startswith("textureoverride"):
            continue
        parsed = component_roles.get(name)
        if parsed:
            component_name, component_suffix = parsed
            history = info.get("vertex_binding_history") or []
            # Frame-specific draws also need their matching inherited UV and
            # position bindings. An unguarded draw still uses the proven fallback.
            if (history and not info["draws"] and not info["drawindexed_auto"]):
                role_history = component_vertex_binding_history.setdefault(
                    component_name.lower(), {})
                role_history.setdefault(component_suffix.lower(), []).extend(
                    history)
            resources_for_component = component_vertex_resources.setdefault(
                component_name.lower(), {})
            for slot, resource in (
                    info.get("vertex_resources_at_end") or {}).items():
                if resource is not None:
                    resources_for_component.setdefault(slot, resource)
            if component_suffix == "Blend":
                blend_resources = component_blend_vertex_resources.setdefault(
                    component_name.lower(), {})
                for slot, resource in (
                        info.get("vertex_resources_at_end") or {}).items():
                    if resource is not None:
                        blend_resources.setdefault(slot, resource)
            animation_bindings = info.get("animation_vertex_bindings") or []
            if animation_bindings:
                component_key = component_name.lower()
                target = component_animation_vertex_bindings.setdefault(
                    component_key, [])
                # Blend overrides are the authored animation source in the
                # supported baked-mesh pattern.  Keep the first matching
                # source for a component so a later ordinary override cannot
                # replace it with unrelated conditional bindings.
                if not target or component_suffix == "Blend":
                    target[:] = []
                    for binding in animation_bindings:
                        resolved = resolve_vertex_info(binding.get("resource"))
                        item = dict(binding)
                        item["file"] = resolved.get("filename")
                        item["stride"] = resolved.get("stride")
                        target.append(item)
        if parsed and component_suffix == "Texcoord":
            component = component_name
            if info["vb1"]:
                component_texcoords[component.lower()] = info["vb1"]

    for name, info in section_info.items():
        if not name.lower().startswith("textureoverride"):
            continue
        parsed = component_roles.get(name)
        if parsed:
            component, role = parsed
            component_key = component.lower()
            if role == "Blend":
                if info["vb0"] and component_key not in component_positions:
                    component_positions[component_key] = info["vb0"]
                if (info["vb1"] and component_key not in component_texcoords
                        and _res_get(resources, info["vb1"]).get("stride", 0)
                        != 32):
                    component_texcoords[component_key] = info["vb1"]
            elif role == "Position":
                if info["vb0"] and component_key not in component_positions:
                    component_positions[component_key] = info["vb0"]

        texture_hash = _extract_hash(name)
        if texture_hash and parsed and parsed[1] == "Blend":
            # Exporters that name sections by hash leave no component name to pair
            # a draw's Blend stream with; the shared hash token still does.
            for slot, resource in (info.get("vertex_resources_at_end") or {}).items():
                if resource is not None:
                    hash_blend_vertex_resources.setdefault(texture_hash, {}).setdefault(slot, resource)
        if texture_hash:
            if info["vb0"] and texture_hash not in hash_positions:
                hash_positions[texture_hash] = info["vb0"]
            vb2_stride = (_res_get(resources, info["vb2"]).get("stride", 0)
                          if info["vb2"] else 0)
            texcoord = ((info["vb2"] if info["vb2"] and vb2_stride != 32
                         else None) or info["vb1"])
            if texcoord and texture_hash not in hash_texcoords:
                hash_texcoords[texture_hash] = texcoord

    component_buffers = {
        component: {
            "position": component_positions[component],
            "texcoord": component_texcoords[component],
        }
        for component in component_positions if component in component_texcoords
    }

    # A saved vb0 refers to the buffer bound at the override, whose Position
    # is supplied by the matching component's vertex override. Only use a
    # unique component pairing and reject competing writes to the saved slot.
    saved_writes = {}
    pairs = {}
    save_re = re.compile(r"^\s*Resource\S+\s*=\s*(ref(?:erence)?\s+)?vb0\s*$", re.I)
    previous_re = re.compile(r"^\s*(Resource\S+)\s*=\s*ref(?:erence)?\s+vb3\s*$", re.I)
    write_re = re.compile(r"^\s*(Resource\S+)\s*=", re.I)
    vb0_re = re.compile(r"^\s*vb0\s*=", re.I)
    vb3_re = re.compile(r"^\s*vb3\s*=", re.I)
    for name, lines in (sections or {}).items():
        component = re.fullmatch(r"TextureOverride(.+)IB", name, re.I)
        position = component_positions.get(component[1].lower()) if component else None
        commands = [parse_command_line(raw).text for raw in lines]
        if any(vb0_re.match(line) for line in commands):
            position = None
        can_pair = position and not any(vb3_re.match(line) for line in commands)
        for index, line in enumerate(commands):
            if match := write_re.match(line):
                save = save_re.match(line)
                source = position if save else None
                saved_writes.setdefault(match[1].lower(), []).append(source)
                if (can_pair and save and save[1] and index + 1 < len(commands)
                        and (partner := previous_re.match(commands[index + 1]))):
                    pairs[partner[1].lower()] = match[1].lower()
    saved_positions = {
        resource: sources[0] for resource, sources in saved_writes.items()
        if len(set(sources)) == 1 and None not in sources
    }
    # A prior-frame stream represents the same geometry only when the draw
    # reverses the captured pair. A standalone vb3 is not a Position.
    swapped_positions = {
        (previous, current): saved_positions[current] for previous, current in pairs.items()
        if current in saved_positions and saved_writes[previous] == [None]
        and len(saved_writes[current]) == 1
    }

    def captured_position(slots):
        current = (slots.get(0) or "").lower()
        return saved_positions.get(current) or swapped_positions.get(
            (current, (slots.get(3) or "").lower()))


    global_ib, global_position, global_texcoord = None, None, None
    for name, info in section_info.items():
        if not name.lower().startswith("commandlist"):
            continue
        if info["ib"] and not global_ib:
            global_ib = info["ib"]
        if info["vb0"] and not global_position:
            global_position = info["vb0"]
        texcoord = info["vb2"] or info["vb1"]
        if texcoord and not global_texcoord:
            global_texcoord = texcoord

    # Even through aliases, conflicting shape bases cannot be resolved by
    # choosing an unrelated float3 stream in declaration order.
    if (global_position and not resolve_vertex_info(global_position).get("filename")
            and global_position.lower() not in shape_results):
        for resource_name, resource_info in resources.items():
            fmt = resource_info.get("format", "")
            if (resource_info.get("filename")
                    and "R32G32B32" in fmt):
                global_position = resource_name
                break

    return {
        "resolve_vertex_info": resolve_vertex_info,
        "captured_position": captured_position,
        "vertex_binding_index": _build_vertex_binding_index(
            section_info, sections or {},
            resource_copy_sources),
        "component_buffers": component_buffers,
        "component_positions": component_positions,
        "component_texcoords": component_texcoords,
        "component_vertex_resources": component_vertex_resources,
        "component_blend_vertex_resources": component_blend_vertex_resources,
        "hash_blend_vertex_resources": hash_blend_vertex_resources,
        "component_animation_vertex_bindings": (
            component_animation_vertex_bindings),
        "component_vertex_binding_history": component_vertex_binding_history,
        "hash_buffers": {
            value: {"position": position, "texcoord": hash_texcoords[value]}
            for value, position in hash_positions.items()
            if value in hash_texcoords
        },
        "global_ib": global_ib,
        "global_position": global_position,
        "global_texcoord": global_texcoord,
    }


__all__ = [
    "_ib_res_to_component", "_ib_index_size", "_extract_hash",
    "_collect_resource_copy_sources", "_resolve_normal_source",
    "_resolve_component_buffers", "_hash_wide_overrides", "_select_draw_sections",
    "VertexBindingIndex",
]
