/** Split a multi-question answer into its question/answer pairs.
 *
 *  Application forms ask several questions at once, so the API answers them as
 *  a "Q:/A:" transcript. Shared by the Resumes page and the Generate page's
 *  final step - both show the same panel, and two copies of this parser would
 *  drift the moment the prompt's formatting changed.
 */
export function splitAnswerBlocks(text: string): { q: string; a: string }[] {
  if (!text.includes("Q:")) return [];
  const blocks: { q: string; a: string }[] = [];
  // Split on each "Q:" that starts a line, keeping what follows.
  for (const chunk of text.split(/^\s*Q:\s*/m)) {
    if (!chunk.trim()) continue;
    const m = chunk.match(/^([\s\S]*?)\n\s*A:\s*([\s\S]*)$/);
    // The prompt numbers the questions, and the model sometimes echoes that
    // numbering back into the label ("1. Why this role?"). Strip it so the card
    // shows the question as the form asks it.
    if (m) blocks.push({ q: m[1].trim().replace(/^\d+[.)]\s*/, ""), a: m[2].trim() });
  }
  return blocks;
}
