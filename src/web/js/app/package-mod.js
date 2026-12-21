// View-only package mods: a model built from game archives plus a mod's containers.
// The bridge decides what a folder is; this module only shows what it reports.

import { setHealthLoader, setHealthReport } from '../panels/health-report.js';
import { t } from '../i18n/index.js';

const $ = (id) => document.getElementById(id);

// Messages the bridge may announce while a load is running (keys are fixed, never browser input).
const LOAD_MESSAGES = new Set(['status.buildingPackageMod']);

export function isPackagePayload(payload) {
  return payload?.metadata?.source_kind === 'game_package';
}

/** Show the bridge's load message while a package mod is built from the game archives. */
export function announceLoadMessage(detail, showLoading) {
  if (LOAD_MESSAGES.has(detail?.key)) showLoading(true, t(detail.key));
}

export function hidePackageCharacters() {
  const select = $('package-character');
  if (!select) return;
  select.hidden = true;
  select.onchange = null;
  select.replaceChildren();
}

function warningText(warning) {
  const key = `package.warning.${warning.code}`;
  return t(key, {
    character: warning.character || '',
    name: warning.name || '',
    detail: warning.message || warning.reason || '',
  });
}

/** Issues for the diagnostics list: bridge warnings plus the switched-off containers shown. */
function packageIssues(info) {
  const issues = (info.warnings || []).map((warning) => ({
    severity: 'warning',
    category: 'package',
    code: `package_${warning.code}`,
    message: warningText(warning),
  }));
  const off = (info.containers || []).filter((item) => !item.enabled).map((item) => item.name);
  if (off.length) {
    issues.push({
      severity: 'warning',
      category: 'package',
      code: 'package_disabled_shown',
      message: t('package.warning.disabled_shown', { name: off.join(', ') }),
    });
  }
  return issues;
}

/** Install the character selector and the package warnings for a displayed package mod. */
export function showPackageMod(payload, onSelect) {
  const info = payload.metadata.package_mod;
  const select = $('package-character');
  hidePackageCharacters();
  if (select && info.characters.length > 1) {
    for (const item of info.characters) {
      const option = document.createElement('option');
      option.value = item.id;
      option.textContent = item.id;
      select.append(option);
    }
    select.value = info.character;
    select.onchange = () => onSelect(select.value);
    select.hidden = false;
  }
  updatePackageWarnings(info, info.warnings);
}

export function updatePackageWarnings(info, warnings) {
  const issues = packageIssues({ ...info, warnings });
  setHealthLoader(null);
  setHealthReport({
    summary: { issues: issues.length, errors: 0, warnings: issues.length },
    files: {},
    issues,
  });
}
