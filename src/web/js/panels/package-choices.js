// Linked and standalone Unreal sections share the same mod-local picker.
import { reportPersistenceFailure } from '../app/bridge.js';
import { t } from '../i18n/index.js';
import { getTexturePreviewSource } from '../mesh/mesh-factory.js';
import { activeMeshes, applyTextureVariant } from '../mesh/mesh-state.js';
import { notifyMeshStateChanged } from '../mesh/mesh-state-events.js';
import { refreshAutomaticTextureBoundaries } from '../mesh/mesh-texture-runs.js';
import { usesPackedNormal } from '../mesh/material-profile.js';
import { textureDisplayLabel, textureFile } from '../textures/texture-key.js';
import { renderDDSPreview } from '../textures/dds-preview.js';

const hints = {
  color: 'texture.diffuse',
  normal: 'texture.normalMap',
  mask: 'inspector.packageMask',
};

function choiceLabel(key, hint, automatic) {
  const name = textureDisplayLabel(key).replace(/\.([a-f0-9]{8})[a-f0-9]{56}$/, '.$1');
  if (automatic) return t('inspector.automatic') + ' / ' + name;
  if (hints[hint]) return t(hints[hint]) + '? / ' + name;
  if (hint === 'srgb') return 'sRGB / ' + name;
  if (hint === 'linear') return 'Linear / ' + name;
  return name;
}

function thumbnail(button, key) {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 40;
  button.appendChild(canvas);
  const observer = new IntersectionObserver(([entry]) => {
    if (!entry.isIntersecting) return;
    observer.disconnect();
    void renderDDSPreview(canvas, getTexturePreviewSource(key), () => canvas.isConnected, {
      size: 80,
      preserveAspect: true,
      preserveAlpha: false,
    }).catch(() => {
      canvas.hidden = true;
    });
  });
  observer.observe(canvas);
}

export function buildPackageChoices(section, mesh) {
  const data = mesh.userData;
  const entry = data.assetEntry;
  const choices = entry.packageChoices;
  const folder = entry.package_material.split('/').slice(0, -1).join('/');
  const description = document.createElement('div');
  description.className = 'inspector-muted';
  description.textContent = t(choices.persistent ? 'inspector.packageHints' : 'inspector.packageSession', {
    name: entry.package_material.split('/').pop(),
  });
  section.appendChild(description);
  section.classList.add('package-choices');

  for (const [role, title, field, slot] of [
    ['diffuse', 'texture.diffuse', 'tex_key', 'defaultTexKey'],
    ['normal_map', 'texture.normalMap', 'normal_map_key', 'defaultNormalMapKey'],
  ]) {
    if (role === 'normal_map' && usesPackedNormal(mesh.material)) continue;
    const items = Object.keys(choices.items).filter((key) => key.startsWith(role + '::'));
    if (!items.length) continue;
    const [suggested, score] = choices.suggestions?.[role] || [];
    const rank = (key) => {
      if (choices.automatic[role] === key) return -2;
      if (key === suggested) return -1;
      return (
        (['color', 'resolved'].includes(choices.items[key]) ? 0 : choices.items[key] === 'srgb' ? 2 : 4) +
        Number(!folder || !key.startsWith(role + '::' + folder + '/'))
      );
    };
    items.sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
    const list = document.createElement('div');
    list.className = 'inspector-texture-list';
    const heading = document.createElement('strong');
    heading.textContent = t(title);
    section.append(heading, list);
    for (const key of [null, ...items]) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'inspector-texture-option';
      button.dataset.textureValue = key || '';
      button.classList.toggle('selected', (entry[field] || null) === key);
      if (key) {
        thumbnail(button, key);
        const label = document.createElement('span');
        label.textContent = choiceLabel(key, choices.items[key], choices.automatic[role] === key);
        if (key === suggested) label.textContent = score + '% / ' + label.textContent;
        button.dataset.tip = textureFile(key);
        button.appendChild(label);
      } else button.textContent = t('inspector.none');
      button.addEventListener('click', async () => {
        if (choices.saving || !activeMeshes.includes(mesh)) return;
        choices.saving = true;
        try {
          const result = await window.pywebview.api.save_package_texture(choices.session, data.semanticKey, role, key);
          if (!result?.saved) throw new Error(result?.error || 'Could not save texture');
          if (!activeMeshes.includes(mesh)) return;
          entry[field] = data[slot] = key;
          if (role === 'diffuse') data.manualTexOverride = undefined;
          applyTextureVariant(mesh);
          refreshAutomaticTextureBoundaries();
          for (const item of list.children) item.classList.toggle('selected', item === button);
          notifyMeshStateChanged([mesh]);
        } catch (error) {
          reportPersistenceFailure(error);
        } finally {
          choices.saving = false;
        }
      });
      list.appendChild(button);
    }
  }
}
