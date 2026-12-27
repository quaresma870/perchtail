export interface NumberedLine {
  number: number
  text: string
}

/** Formats a run of lines as "N: text", one per line, joined by \n --
 * the actual clipboard payload for "copy selected lines with line
 * numbers". Pure so it's testable without a CodeMirror view; the caller
 * (CodeMirrorPane) is responsible for turning a selection into this
 * shape and writing the result to the clipboard. */
export function formatLinesWithNumbers(lines: NumberedLine[]): string {
  return lines.map((line) => `${line.number}: ${line.text}`).join('\n')
}

/** "Copy bookmarked lines": the bookmarked lines in document order, each
 * once, joined by \n; with `withNumbers`, in the format of "Copy with line
 * numbers". `lineText` gives a 1-indexed line's text, or null past the
 * document's end (such a bookmark is left out). */
export function bookmarkedLinesText(
  bookmarks: number[],
  lineText: (line: number) => string | null,
  withNumbers: boolean,
): string {
  const lines: NumberedLine[] = []
  for (const number of [...new Set(bookmarks)].sort((a, b) => a - b)) {
    const text = number >= 1 ? lineText(number) : null
    if (text !== null) lines.push({ number, text })
  }
  return withNumbers ? formatLinesWithNumbers(lines) : lines.map((line) => line.text).join('\n')
}
