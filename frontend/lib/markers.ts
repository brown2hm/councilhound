/** An update's text without the agenda markers the extractor files it under:
 * "[PH-3] Special exception…", "[Matters Presented by Board Members-10] The
 * Board directed…", "[1a] A status update…". They name the agenda slot, which
 * the meeting link beside the text already gives, and read as noise. */
export function stripMarkers(text: string): string {
  return text
    .replace(/\s*\[[^\]\n]{1,80}\]\s*/g, " ")
    .replace(/\s{2,}/g, " ")
    .trim();
}
