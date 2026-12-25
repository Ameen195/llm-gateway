/**
 * When something happened on the visitor's own clock. The sample is moved so that the moment it was
 * made becomes the moment the page was opened. It never looks old, however long ago that was.
 */
export function visitorsTime(startedAt: string, asOf: number, opened: number): number {
  return Date.parse(startedAt) + (opened - asOf);
}
