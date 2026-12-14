"""ZZZ adapter for the existing staged Asset rig/animation extraction workflow."""

import hashlib
from pathlib import Path


from app.assets import animation_keys, opacity as opacity_sidecar
from app.assets.animations import compact_clip, read_clip
from core.games.registry import extraction_profile
from . import animator_sequences, unity_animation, unity_index, unity_original, zzz_index, zzz_layers, unity_morphs, unity_props, zzz_opacity, zzz_runtime, zzz_siblings
from .pipeline import MAX_LIBRARY_BYTES, manifest_props, report_props, clip_id, document, preserve_library, reusable_clip_key, write_document
from .runtime import ExtractionCancelled, check_cancelled, clear_samples
from .unity_native import capture
from .unity_rig import adopt_rig, family, mesh_name_hint, verify_candidates


MAX_CONTROLLERS = 16


def _controller_label(family, name):
    """The suffix naming a character controller (``""`` for battle), or None for another character's.

    Controller names drop the family's internal underscores (``Name_Variant`` clips use
    ``NameVariant_Controller``), so names are compared without them, ending on a token
    boundary. Names only pick candidates; clips still bind through converted pointers.
    """
    compact, position = family.replace("_", ""), 0
    for matched, character in enumerate(name):
        if position == len(compact):
            break
        if character != "_":
            if character != compact[position]:
                return None
            position += 1
    else:
        matched = len(name)
    tokens = name[matched:].split("_")
    if position != len(compact) or tokens[0] or "Controller" not in tokens:
        return None
    return "_".join(token for token in tokens if token and token != "Controller")


def _controller_clips(client, index, keys, pointers, cancel):
    """{controller key: converted clip ids its states' motion leaves play} for the indexed, readable keys.

    A key is (CAB casefold, PathID); ``pointers`` maps a clip's (CAB casefold, PathID) to the
    converted ``(key, duration)`` values it contributes to. Index copies of one controller share
    one read; a controller that is not indexed or cannot be read is left out.
    """
    wanted, copies = set(keys), {}
    for row in index:
        if row["type"] == "AnimatorController" and (row["cab"].casefold(), row["path_id"]) in wanted:
            copies.setdefault((row["cab"].casefold(), row["path_id"]), []).append(row)
    result = {}
    for key in sorted(copies):
        rows = sorted(copies[key], key=unity_index.identity)
        check_cancelled(cancel)
        try:
            controller = client.read(rows[0])
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError):
            continue
        played = set()
        states = controller.get("states") if isinstance(controller, dict) else None
        for state in states if isinstance(states, list) else []:
            motions = state.get("motions") if isinstance(state, dict) else None
            for motion in motions if isinstance(motions, list) else []:
                leaves = motion.get("leaves") if isinstance(motion, dict) else None
                for leaf in leaves if isinstance(leaves, list) else []:
                    if isinstance(leaf, dict) and isinstance(leaf.get("cab"), str) and type(leaf.get("path_id")) is int:
                        played.update(clip[0] for clip in pointers.get((leaf["cab"].casefold(), leaf["path_id"]), ()))
        result[key] = played
    return result


def _family_controllers(client, index, family, cancel):
    """The readable controllers of the character's family (battle, then suffixed ones), as ``dict(label, controller)``.

    Index copies of one controller (the same CAB and PathID in several blocks) are one object;
    different objects sharing a name are never guessed between.
    """
    named = {}
    for row in index:
        label = _controller_label(family, row["name"]) if row["type"] == "AnimatorController" else None
        if label is not None:
            named.setdefault((label, row["name"]), []).append(row)
    result = []
    for label, name in sorted(named)[:MAX_CONTROLLERS]:
        rows = sorted(named[(label, name)], key=unity_index.identity)
        if len({(row["cab"].casefold(), row["path_id"]) for row in rows}) != 1:
            continue
        check_cancelled(cancel)
        try:
            controller = client.read(rows[0])
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(controller, dict):
            result.append(dict(label=label, name=name, controller=controller))
    return result


def _sequences(controllers, pair_states):
    """Authored sequences of the character's controllers (battle, then suffixed ones).

    ``pair_states[n]`` maps the plain states of controller ``n`` to the sets of converted clips of
    their body and skin clip pair; a controller whose layers were not paired has no sequences.
    """
    result, seen, total = [], set(), 0
    for number, entry in enumerate(controllers):
        if number not in pair_states:
            continue
        # A state whose clip pair has block copies converting differently stays unresolved.
        steps = {state: next(iter(values)) for state, values in pair_states[number].items() if len(values) == 1}
        label = entry["label"]
        for item in animator_sequences.derive(entry["controller"], steps, animator_sequences.FRAME_COUNT,
                                              f"{label} · " if label else ""):
            if item["id"] in seen or total + len(item["steps"]) > animator_sequences.MAX_SEQUENCE_TOTAL_STEPS:
                continue
            seen.add(item["id"])
            total += len(item["steps"])
            result.append(item)
            if len(result) == animator_sequences.MAX_SEQUENCES:
                return result
    return result


def _discard_clip(library, entries, existing, source):
    """Remove a clip an earlier extraction wrote (owned by ``source``) that this one now rejects."""
    for key in [key for key, metadata in existing.items() if metadata.get("source") == source]:
        entry, metadata = entries.pop(key), existing.pop(key)
        for name in (entry["file"], metadata["data_file"]):
            if not any(name in (other["file"], existing[other_key]["data_file"]) for other_key, other in entries.items()):
                (library / name).unlink(missing_ok=True)


def _convert_job(client, job, rig, avatar, morphs, companions=(), skinned=frozenset()):
    """Convert one body clip row with its skin-layer clip row and sibling outfit clips.

    ``companions`` are candidate sibling clip rows. Those that complement the body clip (see
    :func:`unity_animation.companion_mask`) supply the bones it leaves unkeyed, unless two of
    them drive the same bones (ambiguous), which uses none. Returns ``(result, layered,
    companion rows)`` where ``result`` is :func:`unity_animation.convert`'s tuple.
    """
    try:
        body = client.read(job["body"])
        skin = client.read(job["skin"]) if job["skin"] is not None else None
        if skin is not None and not unity_animation.has_curves(skin):
            skin = None  # An empty skin clip leaves the body motion unchanged.
        found, hash_to_bone = [], unity_animation.hash_bones(avatar)
        for row in companions:
            try:
                clip = client.read(row)
                paths = unity_animation.companion_mask(body, skin, job["mask"], clip, hash_to_bone, skinned)
            except (ValueError, KeyError, TypeError):
                continue  # An unreadable sibling clip leaves the body clip as it is.
            if paths is not None:
                found.append((row, clip, paths))
        if sum(len(paths) for _row, _clip, paths in found) != len(frozenset().union(*(paths for _row, _clip, paths in found))):
            found = []

        def convert():
            return unity_animation.convert(body, client.work, rig, avatar, morphs, layer=skin, mask=job["mask"],
                                         max_unresolved=job["unresolved"],
                                         companions=[(clip, paths) for _row, clip, paths in found])
        result = convert()
        if found:
            # Only one of several outfits standing in one place is drawn, so those siblings are not added.
            own = [{hash_to_bone[path] for path in paths} for _row, _clip, paths in found]
            body_bones = set(result[5]).difference(*own)
            apart = [item for item, bones in zip(found, own)
                     if zzz_siblings.stands_apart(rig, result[0], result[1], body_bones, bones)]
            if len(apart) != len(found):
                found = apart
                result = convert()
        return result, skin is not None, [row for row, _clip, _paths in found]
    finally:
        # Sample buffers belong to a single clip.
        clear_samples(client.work)


def _paired_jobs(controllers, index):
    """Conversion jobs for every controller's paired states, plus the plain states each job plays.

    A job is one body clip row and its skin clip row (a clip with copies in several blocks gives
    one job per combination, as unproven copies stay separate clips). Returns ``(jobs, pair_states,
    skipped)``; ``pair_states[n]`` (filled while converting) exists only for controllers whose
    layers were paired. A job repeating across controllers (same rows and mask) is converted once.
    """
    lookup = zzz_layers.clip_lookup(index)
    jobs, job_index, pair_states, skipped = [], {}, {}, []
    for number, entry in enumerate(controllers):
        label = entry["name"]
        try:
            layer = zzz_layers.skin_layer(entry["controller"])
            pairs, pair_skipped = zzz_layers.state_pairs(entry["controller"], lookup, layer)
        except ValueError as error:
            skipped.append(dict(name=label, reason=str(error)))
            continue
        skipped += [{**item, "name": f"{label} / {item['name']}"} for item in pair_skipped]
        pair_states[number] = {}
        mask = zzz_layers.mask_hashes(layer)
        for pair in pairs:
            for body in pair["body"]:
                for skin in pair["skin"] or (None,):
                    key = unity_index.identity(body), skin and unity_index.identity(skin), mask if skin else frozenset()
                    job = job_index.get(key)
                    if job is None:
                        job = job_index[key] = dict(body=body, skin=skin, mask=key[2], states=[],
                                                    unresolved=unity_animation.MAX_PAIRED_UNRESOLVED_TRACKS)
                        jobs.append(job)
                    job["states"] += [(number, state) for state in pair["state_indices"]]
    return jobs, pair_states, skipped


def build(client, root, record, output, query, progress, cancel, index=None):
    captured, fingerprints = capture(root, record, extraction=zzz_runtime.EXTRACTION)
    if index is None:
        index = zzz_index.scan(client, client.root, progress, cancel)
    progress("search", 0, 0)
    chosen = verify_candidates(client, captured, index, query, cancel,
                               label=extraction_profile(zzz_runtime.EXTRACTION).label)
    avatar = chosen["avatar"]
    progress("rig", 1, 1)
    asset, output = Path(root) / record["path"], Path(output)
    library = output / "Animation"
    library.mkdir(parents=True)
    rig, previous = adopt_rig(asset, chosen, captured)
    validated_morphs = set()
    entries = preserve_library(asset, library, rig, previous, validated_morphs=validated_morphs)
    existing = {key: document(library / entry["file"]) for key, entry in entries.items()}
    facial = unity_morphs.prepare(chosen, captured, index)
    # An install keeps outdated block copies of a clip beside the patched one the game plays.
    outdated = zzz_index.outdated_copies(getattr(client, "root", None), [row for row in index if row["type"] == "AnimationClip"])
    rows = [row for row in index if row["type"] != "AnimationClip" or unity_index.identity(row) not in outdated]
    for source in sorted(outdated):
        _discard_clip(library, entries, existing, source)
    clips = [row for row in rows if row["type"] == "AnimationClip" and row["name"].startswith(chosen["family"] + "_Ani_")]
    if not clips or len(clips) > 4096:
        raise ValueError(f"No bounded character animation set was found for the verified {zzz_runtime.label()} Avatar.")
    # The controllers play body clips (often the base outfit's) under the family's masked skin
    # layer, so clips come from paired states first; family clips no state pairs convert on their own.
    controllers = _family_controllers(client, index, chosen["family"], cancel)
    jobs, pair_states, skipped = _paired_jobs(controllers, rows)
    used = {unity_index.identity(row) for job in jobs for row in (job["body"], job["skin"]) if row is not None}
    for row in clips:
        if unity_index.identity(row) not in used:
            jobs.append(dict(body=row, skin=None, mask=frozenset(), unresolved=None, states=[]))
    if len(jobs) > 4096:
        raise ValueError(f"No bounded character animation set was found for the verified {zzz_runtime.label()} Avatar.")
    # A clip keying no bone any captured mesh is skinned to (a companion's own bones) moves nothing of the model.
    skinned = {bone for palette in rig["components"] for bone in palette["bone_map"].values()}
    # Sibling outfits of the prefab (another family's renderers on skeletons this family's clips never key).
    companions = zzz_siblings.Companions(rows, zzz_siblings.avatar_families(rows, family), chosen["family"],
                                         [rig["bones"][bone]["name"] for bone in sorted(skinned)])
    imported, provenance, seen, claimed = 0, [], {}, set()
    # (CAB casefold, PathID) -> the (clip key, duration) values of the converted clips a clip takes part in.
    pointers = {}
    for number, job in enumerate(jobs):
        progress("convert", number, len(jobs))
        check_cancelled(cancel)
        skin = job["skin"]
        name = (skin or job["body"])["name"]
        if skin:
            # The skin clip's own identity keeps a re-extraction replacing its earlier skin-only clip.
            source = unity_index.identity(skin)
            if source in claimed:
                source = zzz_layers.pair_source(job)
            claimed.add(source)
        else:
            source = unity_index.identity(job["body"])
        try:
            (binary, frames, duration, unsupported, morph, keyed, root_motion), layered, siblings = _convert_job(
                client, job, rig, avatar, facial["bindings"], companions.candidates(job["body"]["name"]), skinned)
        except ExtractionCancelled:
            raise
        except (ValueError, KeyError, TypeError) as error:
            reason = str(error) if isinstance(error, ValueError) else "Unsupported or incompatible native clip."
            skipped.append(dict(source=source, name=name, reason=reason))
            continue
        if skinned.isdisjoint(keyed):
            skipped.append(dict(source=source, name=name, reason="The clip moves no bone the model's meshes use."))
            _discard_clip(library, entries, existing, source)
            continue
        digest = hashlib.sha256(binary).hexdigest()
        duplicate = name, digest
        if duplicate in seen:
            value = seen[duplicate]
        else:
            key = reusable_clip_key(entries, existing, source, name, {digest})
            if key is None:
                key = clip_id(name, source, set(entries))
                if (library / (key + ".json")).exists() or (library / (key + ".bin")).exists():
                    raise ValueError("Extracted clips conflict with preserved user files.")
            # Bones no track writes hold their rest row; store them once instead of in every frame.
            compact = compact_clip(binary, frames, len(rig["bones"]), keyed)
            if compact is not None:
                binary = compact
            metadata = dict(format="mod-viewer-animation", version=2, coordinate_space="asset", layout="frame-major-tqs-f32le",
                            skeleton_id=rig["id"], frame_count=frames, bone_count=len(rig["bones"]), duration=duration,
                            data_file=key + ".bin", sha256=hashlib.sha256(binary).hexdigest(), source=source,
                            omitted_non_transform_channels=unsupported, keyed_bones=keyed,
                            **({"storage": "keyed"} if compact is not None else {}))
            if layered:
                metadata["layers"] = dict(body_source=unity_index.identity(job["body"]), body_name=job["body"]["name"],
                                          skin_source=unity_index.identity(skin), skin_name=skin["name"],
                                          mask_bones=len(job["mask"]))
            if siblings:
                metadata["companions"] = [dict(source=unity_index.identity(row), name=row["name"]) for row in siblings]
            if morph:
                metadata["morphs"] = unity_morphs.export_glb(facial, morph, frames, duration, library)
                metadata["blend_shape_clamp"] = morph["clamp"]
            if root_motion:
                metadata["root_motion"] = root_motion
            (library / (key + ".bin")).write_bytes(binary)
            write_document(library / (key + ".json"), metadata, 1024 * 1024)
            entry = dict(id=key, name=name[:128], file=key + ".json", duration=duration)
            read_clip(str(library), entry, rig, validated_morphs=validated_morphs)
            entries[key], existing[key] = entry, metadata
            value = seen[duplicate] = (key, duration)
            provenance.append(dict(id=key, source=source, omitted_non_transform_channels=unsupported,
                                   facial_glb=metadata.get("morphs", {}).get("file")))
            imported += 1
            if len(entries) > 1024 or sum(file.stat().st_size for file in library.rglob("*") if file.is_file()) > MAX_LIBRARY_BYTES:
                raise ValueError("The extracted animation library exceeds its size limit.")
        for row in (job["body"], skin):
            if row is None:
                continue
            pointers.setdefault((row["cab"].casefold(), row["path_id"]), set()).add(value)
        for position, state in job["states"]:
            pair_states[position].setdefault(state, set()).add(value)
    if not imported:
        raise ValueError(f"No compatible {zzz_runtime.label()} animation clips could be converted. Existing Asset files were preserved.")
    sequences = _sequences(controllers, pair_states)
    # Weapons the capture never drew; a failure leaves the clips unaffected.
    props, skipped_props, prop_error = [], [], None
    try:
        # Each prop's clip windows come from the clips just written (validated again on read).
        written = ((key, *read_clip(str(library), entry, rig, validated_morphs=validated_morphs))
                   for key, entry in entries.items())
        props, skipped_props = unity_props.extract(
            client, chosen, rig, index, library, cancel,
            lambda family, row, named=mesh_name_hint(index): named(family, row["name"]),
            captured, asset, clips=written, alternates=True,
            controller_clips=lambda keys: _controller_clips(client, index, keys, pointers, cancel))
    except ExtractionCancelled:
        raise
    except (ValueError, KeyError, TypeError, OSError) as error:
        prop_error = str(error) if isinstance(error, ValueError) else "The props could not be extracted."
    opacity_objects, opacity_unread, opacity_error = zzz_opacity.component_opacity(client, index, chosen, captured, cancel)
    # The bones an outfit's skin layer owns (its cloth chains) run on the game's physics in the body clips it overlays.
    hash_to_bone = unity_animation.hash_bones(avatar)
    owned = {hash_to_bone[path] for job in jobs for path in job["mask"] if path in hash_to_bone}
    manifest = dict(format="mod-viewer-animations", version=1, skeleton_id=rig["id"],
                    clips=list(entries.values()), sequences=sequences,
                    runtime_bones=animation_keys.runtime_bones(rig, existing.values(), owned))
    # An outfit also plays the clips of its extracted original character, read in place.
    original = unity_original.find(root, zzz_runtime.EXTRACTION, chosen["family"], rig)
    if original:
        manifest["original"] = original[0]
    if props:
        manifest["props"] = manifest_props(props)
    write_document(library / "manifest.json", manifest, 1024 * 1024)
    write_document(output / "Rig.json", {key: value for key, value in rig.items() if key != "id"}, 2 * 1024 * 1024)
    opacity_sidecar.write(output, opacity_objects)
    report = dict(format="mod-viewer-rig-extraction", version=1, game=zzz_runtime.EXTRACTION, skeleton_id=rig["id"], skeleton=chosen["source"],
                  family=chosen["family"],
                  meshes=chosen["meshes"], proven_components=len(chosen["matched"]), unmatched_components=len(captured) - len(chosen["matched"]),
                  bones=len(rig["bones"]), clips=len(entries), imported=imported, secondary=0, sequences=len(sequences), skipped=len(skipped),
                  skipped_details=skipped, animations=provenance,
                  props=report_props(props),
                  skipped_props=skipped_props, opacity_components=sum(len(rows) for rows in opacity_objects.values()),
                  unread_opacity=opacity_unread, **({"opacity_error": opacity_error} if opacity_error else {}),
                  **({"prop_error": prop_error} if prop_error else {}),
                  **({"shared_from": original[0]["asset"], "shared_clips": len(original[1]["clips"])} if original else {}),
                  **({"posed_bones": chosen["posed"]} if chosen["posed"] else {}))
    write_document(output / "RigExtraction.json", report, 4 * 1024 * 1024)
    return report, fingerprints
