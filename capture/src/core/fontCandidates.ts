// Font families probed when Local Font Access is not used: common Windows (+ Office), macOS, Linux, Android
// and iOS families. A probe can only confirm names on this list; the result is never "complete".
export const FONT_CANDIDATES: string[] = [
  // Windows
  'Arial', 'Arial Black', 'Arial Narrow', 'Bahnschrift', 'Calibri', 'Cambria', 'Cambria Math', 'Candara',
  'Cascadia Code', 'Cascadia Mono', 'Comic Sans MS', 'Consolas', 'Constantia', 'Corbel', 'Courier New', 'Ebrima',
  'Franklin Gothic Medium', 'Gabriola', 'Gadugi', 'Georgia', 'HoloLens MDL2 Assets', 'Impact', 'Ink Free',
  'Javanese Text', 'Leelawadee UI', 'Lucida Console', 'Lucida Sans Unicode', 'Malgun Gothic', 'Marlett',
  'Microsoft Himalaya', 'Microsoft JhengHei', 'Microsoft New Tai Lue', 'Microsoft PhagsPa', 'Microsoft Sans Serif',
  'Microsoft Tai Le', 'Microsoft YaHei', 'Microsoft Yi Baiti', 'MingLiU-ExtB', 'Mongolian Baiti', 'MS Gothic',
  'MS PGothic', 'MS UI Gothic', 'MS Mincho', 'MV Boli', 'Myanmar Text', 'Nirmala UI', 'Palatino Linotype',
  'Segoe Fluent Icons', 'Segoe MDL2 Assets', 'Segoe Print', 'Segoe Script', 'Segoe UI', 'Segoe UI Emoji',
  'Segoe UI Historic', 'Segoe UI Symbol', 'Segoe UI Variable', 'SimSun', 'NSimSun', 'SimHei', 'Sitka Text', 'Sylfaen',
  'Symbol', 'Tahoma', 'Times New Roman', 'Trebuchet MS', 'Verdana', 'Webdings', 'Wingdings', 'Yu Gothic', 'Yu Mincho',
  'Aptos', 'Batang', 'Gulim', 'Dotum', 'Gungsuh', 'PMingLiU', 'MingLiU', 'KaiTi', 'FangSong', 'DFKai-SB', 'Meiryo',
  'Meiryo UI', 'Mangal', 'Latha', 'Raavi', 'Shruti', 'Tunga', 'Gautami', 'Kartika', 'Vrinda', 'Iskoola Pota',
  // the other names Windows gives those fonts' files (their weights, the variable fonts' named instances) and Windows
  // 11's newer families: a capture without them was a closed set iphey called "inconsistent browser fingerprint
  // (butterfly)"; with them, Trustworthy
  'Calibri Light', 'Candara Light', 'Corbel Light', 'Leelawadee UI Semilight', 'Malgun Gothic Semilight',
  'Microsoft JhengHei Light', 'Microsoft JhengHei UI', 'Microsoft JhengHei UI Light', 'Microsoft YaHei Light',
  'Microsoft YaHei UI', 'Microsoft YaHei UI Light', 'MingLiU_HKSCS-ExtB', 'MingLiU_MSCS-ExtB', 'PMingLiU-ExtB',
  'Nirmala UI Semilight', 'Nirmala Text', 'Nirmala Text Semilight', 'Segoe UI Black', 'Segoe UI Light', 'Segoe UI Semibold',
  'Segoe UI Semilight', 'Segoe UI Variable Display', 'Segoe UI Variable Small', 'Segoe UI Variable Text', 'Sitka',
  'Sitka Small', 'Sitka Banner', 'Sitka Display', 'Sitka Heading', 'Sitka Subheading', 'Yu Gothic Light',
  'Yu Gothic Medium', 'Yu Gothic UI', 'Yu Gothic UI Light', 'Yu Gothic UI Semibold', 'Yu Gothic UI Semilight',
  'Sans Serif Collection', 'SimSun-ExtB', 'Franklin Gothic',
  'Kalinga', 'Khmer UI', 'Lao UI', 'Leelawadee', 'Estrangelo Edessa', 'Euphemia', 'Gisha', 'Aharoni', 'David',
  'Miriam', 'Narkisim', 'Rod', 'FrankRuehl', 'Levenim MT', 'Andalus', 'Arabic Typesetting', 'Simplified Arabic',
  'Traditional Arabic', 'Sakkal Majalla', 'Urdu Typesetting', 'Angsana New', 'Browallia New', 'Cordia New',
  'DilleniaUPC', 'IrisUPC', 'JasmineUPC', 'Plantagenet Cherokee', 'Microsoft Uighur', 'Utsaah', 'Vani', 'Vijaya',
  // Microsoft Office
  'Agency FB', 'Algerian', 'Arial Rounded MT Bold', 'Baskerville Old Face', 'Bauhaus 93', 'Bell MT', 'Berlin Sans FB',
  'Bernard MT Condensed', 'Bodoni MT', 'Book Antiqua', 'Bookman Old Style', 'Bradley Hand ITC', 'Britannic Bold',
  'Broadway', 'Brush Script MT', 'Californian FB', 'Calisto MT', 'Castellar', 'Centaur', 'Century', 'Century Gothic',
  'Century Schoolbook', 'Chiller', 'Colonna MT', 'Cooper Black', 'Copperplate Gothic Bold', 'Curlz MT',
  'Edwardian Script ITC', 'Elephant', 'Engravers MT', 'Eras Medium ITC', 'Felix Titling', 'Footlight MT Light', 'Forte',
  'Freestyle Script', 'French Script MT', 'Garamond', 'Gigi', 'Gill Sans MT', 'Gill Sans Ultra Bold', 'Goudy Old Style',
  'Goudy Stout', 'Haettenschweiler', 'Harlow Solid Italic', 'Harrington', 'High Tower Text', 'Imprint MT Shadow',
  'Informal Roman', 'Jokerman', 'Juice ITC', 'Kristen ITC', 'Kunstler Script', 'Lucida Bright', 'Lucida Calligraphy',
  'Lucida Fax', 'Lucida Handwriting', 'Lucida Sans', 'Lucida Sans Typewriter', 'Magneto', 'Maiandra GD',
  'Matura MT Script Capitals', 'Mistral', 'Modern No. 20', 'Monotype Corsiva', 'MS Outlook', 'MS Reference Sans Serif',
  'MS Reference Specialty', 'Niagara Engraved', 'Niagara Solid', 'OCR A Extended', 'Old English Text MT', 'Onyx',
  'Palace Script MT', 'Papyrus', 'Parchment', 'Perpetua', 'Playbill', 'Poor Richard', 'Pristina', 'Rage Italic',
  'Ravie', 'Rockwell', 'Script MT Bold', 'Showcard Gothic', 'Snap ITC', 'Stencil', 'Tempus Sans ITC', 'Tw Cen MT',
  'Viner Hand ITC', 'Vivaldi', 'Vladimir Script', 'Wide Latin', 'Wingdings 2', 'Wingdings 3',
  // macOS and iOS
  'American Typewriter', 'Andale Mono', 'Apple Braille', 'Apple Chancery', 'Apple Color Emoji', 'Apple SD Gothic Neo',
  'Apple Symbols', 'AppleGothic', 'AppleMyungjo', 'Arial Hebrew', 'Arial Unicode MS', 'Avenir', 'Avenir Next',
  'Avenir Next Condensed', 'Ayuthaya', 'Baghdad', 'Bangla Sangam MN', 'Baskerville', 'Beirut', 'Big Caslon',
  'Bodoni 72', 'Bodoni 72 Oldstyle', 'Bodoni 72 Smallcaps', 'Bodoni Ornaments', 'Bradley Hand', 'Chalkboard',
  'Chalkboard SE', 'Chalkduster', 'Charter', 'Cochin', 'Copperplate', 'Corsiva Hebrew', 'Courier', 'Damascus',
  'DecoType Naskh', 'Devanagari MT', 'Devanagari Sangam MN', 'Didot', 'DIN Alternate', 'DIN Condensed', 'Diwan Kufi', 'Diwan Thuluth',
  'Euphemia UCAS', 'Farah', 'Farisi', 'Futura', 'Galvji', 'GB18030 Bitmap', 'Geeza Pro', 'Geneva', 'Gill Sans', 'Grantha Sangam MN',
  'Gujarati Sangam MN', 'Gurmukhi MN', 'Heiti SC', 'Heiti TC', 'Helvetica', 'Helvetica Neue', 'Herculanum',
  'Hiragino Kaku Gothic ProN', 'Hiragino Maru Gothic ProN', 'Hiragino Mincho ProN', 'Hiragino Sans', 'Hiragino Sans GB',
  'Hoefler Text', 'InaiMathi', 'ITF Devanagari', 'Kailasa', 'Kannada Sangam MN', 'Kefa', 'Khmer Sangam MN',
  'Kohinoor Bangla', 'Kohinoor Devanagari', 'Kohinoor Telugu', 'Kokonor', 'Krungthep', 'KufiStandardGK',
  'Lao Sangam MN', 'Lucida Grande', 'Luminari', 'Malayalam Sangam MN', 'Marker Felt', 'Menlo', 'Mishafi', 'Monaco',
  'Mshtakan', 'Mukta Mahee', 'Muna', 'Myanmar Sangam MN', 'Nadeem', 'New Peninim MT', 'New York', 'Noteworthy',
  'Noto Nastaliq Urdu', 'Optima', 'Oriya Sangam MN', 'Palatino', 'Party LET', 'Phosphate', 'PingFang HK',
  'PingFang SC', 'PingFang TC', 'PT Mono', 'PT Sans', 'PT Sans Caption', 'PT Sans Narrow', 'PT Serif',
  'PT Serif Caption', 'Raanana', 'Sana', 'Sathu', 'Savoye LET', 'Shree Devanagari 714', 'SignPainter', 'Silom',
  'Sinhala Sangam MN', 'Skia', 'Snell Roundhand', 'Songti SC', 'Songti TC', 'STIXGeneral', 'STIX Two Math',
  'STIX Two Text', 'Sukhumvit Set', 'Tamil Sangam MN', 'Telugu Sangam MN', 'Thonburi', 'Times', 'Trattatello',
  'Waseem', 'Zapf Dingbats', 'Zapfino', 'SF Pro', 'SF Pro Display', 'SF Pro Text', 'SF Pro Rounded', 'SF Mono',
  'SF Compact', 'STHeiti', 'STSong', 'STKaiti', 'STFangsong', 'Apple LiGothic', 'Apple LiSung', 'BiauKai', 'LiHei Pro',
  'LiSong Pro', 'Osaka', 'YuGothic', 'YuMincho', 'Klee', 'Tsukushi A Round Gothic', 'Toppan Bunkyu Gothic',
  'Academy Engraved LET', 'Al Nile', 'Al Tarikh', 'Gotham', 'Kohinoor Gujarati', 'Arial Hebrew Scholar',
  // Linux and ChromeOS
  'DejaVu Sans', 'DejaVu Sans Mono', 'DejaVu Serif', 'DejaVu Sans Condensed', 'DejaVu Serif Condensed', 'DejaVu Math TeX Gyre',
  'Liberation Sans', 'Liberation Serif', 'Liberation Mono', 'Liberation Sans Narrow', 'Noto Sans', 'Noto Serif',
  'Noto Mono', 'Noto Sans Mono', 'Noto Color Emoji', 'Noto Emoji', 'Noto Sans CJK JP', 'Noto Sans CJK SC',
  'Noto Sans CJK TC', 'Noto Sans CJK KR', 'Noto Serif CJK JP', 'Noto Serif CJK SC', 'Noto Sans Arabic',
  'Noto Naskh Arabic', 'Noto Kufi Arabic', 'Noto Sans Hebrew', 'Noto Sans Devanagari', 'Noto Sans Bengali',
  'Noto Sans Tamil', 'Noto Sans Thai', 'Noto Sans Armenian', 'Noto Sans Georgian', 'Noto Sans Ethiopic',
  'Noto Sans Symbols', 'Noto Sans Symbols 2', 'Noto Sans Math', 'Noto Music', 'Ubuntu', 'Ubuntu Mono',
  'Ubuntu Condensed', 'Ubuntu Sans', 'Cantarell', 'Droid Sans', 'Droid Sans Mono', 'Droid Serif', 'Droid Sans Fallback',
  'FreeSans', 'FreeSerif', 'FreeMono', 'Nimbus Sans', 'Nimbus Sans L', 'Nimbus Sans Narrow', 'Nimbus Roman',
  'Nimbus Roman No9 L', 'Nimbus Mono PS', 'Nimbus Mono L', 'URW Bookman', 'URW Gothic', 'URW Palladio L', 'P052',
  'C059', 'Z003', 'D050000L', 'Standard Symbols PS', 'Bitstream Vera Sans', 'Bitstream Vera Sans Mono',
  'Bitstream Vera Serif', 'Bitstream Charter', 'Courier 10 Pitch', 'Linux Libertine O', 'Linux Biolinum O',
  'Open Sans', 'Source Code Pro', 'Source Sans Pro', 'Source Sans 3', 'Source Serif Pro', 'Source Han Sans',
  'Fira Sans', 'Fira Mono', 'Fira Code', 'Hack', 'Inconsolata', 'Terminus', 'Oxygen', 'Oxygen Mono', 'JetBrains Mono',
  'Lato', 'Montserrat', 'Inter', 'Cousine', 'Arimo', 'Tinos', 'Carlito', 'Caladea', 'Gelasio', 'Gentium',
  'Gentium Plus', 'Comfortaa', 'Quicksand', 'TeX Gyre Adventor', 'TeX Gyre Bonum', 'TeX Gyre Chorus',
  'TeX Gyre Cursor', 'TeX Gyre Heros', 'TeX Gyre Pagella', 'TeX Gyre Schola', 'TeX Gyre Termes',
  'Latin Modern Roman', 'Latin Modern Mono', 'Latin Modern Sans', 'Lohit Devanagari', 'Lohit Tamil', 'Lohit Bengali',
  'WenQuanYi Micro Hei', 'WenQuanYi Zen Hei', 'AR PL UMing CN', 'AR PL UKai CN', 'TakaoGothic', 'IPAGothic',
  'IPAMincho', 'VL Gothic', 'UnDotum', 'Baekmuk Gulim', 'NanumGothic', 'NanumMyeongjo', 'Khmer OS', 'Padauk',
  'Abyssinica SIL', 'Tlwg Typo', 'Tlwg Mono', 'Purisa', 'Loma', 'Garuda', 'Kinnari', 'Norasi', 'Umpush', 'Waree',
  'Sawasdee', 'Laksaman', 'OpenSymbol', 'Symbola', 'Unifont', 'Mitra Mono', 'Google Sans', 'Google Sans Text',
  // Android
  'Roboto', 'Roboto Condensed', 'Roboto Mono', 'Roboto Slab', 'Roboto Flex', 'Product Sans', 'Cutive Mono',
  'Coming Soon', 'Dancing Script', 'Carrois Gothic SC', 'Samsung Sans', 'SamsungOne', 'SEC Roboto Light',
  'sans-serif-condensed', 'sans-serif-light', 'sans-serif-medium', 'sans-serif-thin', 'serif-monospace', 'casual',
  'OnePlus Sans', 'MiSans', 'HarmonyOS Sans', 'Clock2017L', 'Noto Sans Adlam', 'Noto Sans Telugu', 'Noto Sans Kannada',
  'Noto Sans Malayalam', 'Noto Sans Gujarati', 'Noto Sans Gurmukhi', 'Noto Sans Sinhala', 'Noto Sans Khmer',
  'Noto Sans Lao', 'Noto Sans Myanmar', 'Noto Sans Tibetan', 'Noto Serif Bengali', 'Noto Serif Devanagari',
]

const TEST = 'mmmmmmmmmmlli1WQgy@#&ÅÆЖשَم中あ한'
const GENERICS = ['serif', 'sans-serif', 'monospace'] as const

/**
 * Families from the candidate list that render, by two independent tests:
 * width/extent against serif, sans-serif and monospace baselines (a family that is itself the fallback of one generic
 * still differs from the other two), and FontFace local() loading, which does not depend on fallbacks at all
 * (it matches full font / PostScript names, so it catches a family that is the fallback of every generic).
 */
export async function probeFonts(candidates = FONT_CANDIDATES): Promise<string[]> {
  const ctx = document.createElement('canvas').getContext('2d')
  if (!ctx) throw new Error('canvas 2d is not available')
  const metric = (font: string) => {
    ctx.font = font
    const m = ctx.measureText(TEST)
    return `${m.width}|${m.actualBoundingBoxAscent}|${m.actualBoundingBoxDescent}`
  }
  const base = GENERICS.map((g) => metric(`72px ${g}`))
  const byWidth = new Set(candidates.filter((f) => GENERICS.some((g, i) => metric(`72px "${f}", ${g}`) !== base[i])))
  const byLocal = typeof FontFace === 'undefined' ? [] : await Promise.all(candidates.map((f, i) => loadsLocally(f, i)))
  return candidates.filter((f, i) => byWidth.has(f) || byLocal[i]).sort()
}

async function loadsLocally(family: string, i: number): Promise<boolean> {
  try {
    await new FontFace(`lds-probe-${i}`, `local("${family}")`).load()
    return true
  } catch {
    return false
  }
}

export interface LocalFont {
  family: string
  style: string
  postscriptName: string
  /** The font file's bytes (FontData.blob(): a collection's whole file). */
  blob?: () => Promise<Blob>
}

/** Start Local Font Access. Call it synchronously inside a click handler (or in verify mode, permission granted). */
export function requestLocalFonts(): Promise<unknown[]> | null {
  const q = (window as unknown as { queryLocalFonts?: () => Promise<unknown[]> }).queryLocalFonts
  if (!q) return null
  const p = q.call(window)
  p.catch(() => {}) // handled later by the fonts collector; avoids an "uncaught in promise" report meanwhile
  return p
}

export const hasLocalFontAccess = () => 'queryLocalFonts' in window
