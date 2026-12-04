// Writes backend/lds/services/country_languages.json: each ISO 3166-1 region's likely language from CLDR's likely
// subtags ("und-DE" -> de-Latn-DE -> "de-DE"), through this Node's ICU; and, for that tag and the region's English
// (en-IN), the name Chrome on Android gives its one TTS voice there: the language and the country named in the
// language (Locale.getDisplayLanguage() + " " + getDisplayCountry(), Android's ICU: "Deutsch Deutschland").
// Rerun after an ICU/CLDR update:
//   node scripts/country_languages.mjs
import { writeFileSync } from "node:fs";
const names = new Intl.DisplayNames(["en"], { type: "region" });
const out = {};
const voices = {};
const voiceName = (tag) => {
  const l = new Intl.Locale(tag);
  return `${new Intl.DisplayNames([tag], { type: "language" }).of(l.language)} ${new Intl.DisplayNames([tag], { type: "region" }).of(l.region)}`;
};
for (let a = 65; a <= 90; a++) {
  for (let b = 65; b <= 90; b++) {
    const cc = String.fromCharCode(a, b);
    let name;
    try { name = names.of(cc); } catch { continue; }
    if (!name || name === cc) continue;
    const m = new Intl.Locale("und-" + cc).maximize();
    if (m.region === cc && m.language !== "und") out[cc] = `${m.language}-${cc}`;
    for (const tag of [out[cc], `en-${cc}`]) if (tag) voices[tag] = voiceName(tag);
  }
}
const file = new URL("../backend/lds/services/country_languages.json", import.meta.url);
writeFileSync(file, JSON.stringify({ cldr: process.versions.cldr, icu: process.versions.icu, regions: out, android_voices: voices }, null, 1) + "\n");
console.log(Object.keys(out).length, "regions, CLDR", process.versions.cldr);
