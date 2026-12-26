export const deliveryTiers = ["720", "1080", "1440"] as const;
export const deliveryAspects = ["16:9", "9:16", "1:1", "4:5"] as const;

export function outputFor(aspect: string, shortEdge: number) {
  const wideEdge = Math.round(shortEdge * 16 / 9);
  switch (aspect) {
    case "9:16": return { width: shortEdge, height: wideEdge };
    case "1:1": return { width: shortEdge, height: shortEdge };
    case "4:5": return { width: shortEdge, height: shortEdge * 5 / 4 };
    default: return { width: wideEdge, height: shortEdge };
  }
}
