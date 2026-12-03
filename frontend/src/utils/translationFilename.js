const OUTPUT_SUFFIXES = ['_单语', '_原文-译文', '_译文-原文', '_双语对照', '_双语']

export function translatedBaseName(value) {
  const name = String(value || '').split(/[\\/]/).pop()
  const extensionIndex = name.lastIndexOf('.')
  let base = extensionIndex > 0 ? name.slice(0, extensionIndex) : name

  let changed = true
  while (changed) {
    changed = false
    for (const suffix of OUTPUT_SUFFIXES) {
      if (base.endsWith(suffix)) {
        base = base.slice(0, -suffix.length)
        changed = true
        break
      }
    }
  }
  return base || 'document'
}

export function bilingualDownloadFilename(value, order = 'source') {
  const name = String(value || 'document.docx')
  const extensionIndex = name.lastIndexOf('.')
  const extension = extensionIndex > 0 ? name.slice(extensionIndex) : '.docx'
  const suffix = order === 'target' ? '_译文-原文' : '_原文-译文'
  return `${translatedBaseName(name)}${suffix}${extension}`
}
