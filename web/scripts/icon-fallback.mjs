// Open-source still drawings for unlicensed builds. These are Lucide shapes,
// never extracted from the premium registry. Keep the application's normal
// Jiggicon component API, accessibility, size and forwarded-ref behavior.
import { icons } from "lucide";

const names = {
  add: "Plus", agents: "BotMessageSquare", "arrow-sync": "RefreshCw",
  "arrow-trending": "TrendingUp", "arrow-trending-down": "TrendingDown",
  checkmark: "Check", "checkmark-circle": "CircleCheck", "checkmark-starburst": "BadgeCheck",
  "chevron-double-left": "ChevronsLeft", "chevron-double-right": "ChevronsRight",
  "chevron-up-down": "ChevronsUpDown", "coin-multiple": "Coins", "currency-dollar": "DollarSign",
  delete: "Trash2", desktop: "Monitor", dismiss: "X", "document-arrow-up": "FileUp",
  "document-text": "FileText", edit: "Pencil", "error-circle": "CircleAlert", filter: "ListFilter",
  grid: "LayoutGrid", more: "Ellipsis", "more-vertical": "EllipsisVertical", navigation: "Menu",
  news: "Newspaper", payment: "CreditCard", people: "Users", "person-add": "UserPlus",
  "plug-disconnected": "Unplug", prohibited: "Ban", pulse: "Activity",
  "question-circle": "CircleQuestionMark", "shield-checkmark": "ShieldCheck",
  "shield-error": "ShieldAlert", "spinner-arc": "LoaderCircle", subtract: "Minus",
  "video-clip": "Clapperboard", warning: "TriangleAlert", "weather-sunny": "Sun",
};

const shapes = new Set(["path", "circle", "line", "rect", "ellipse", "polygon", "polyline"]);
const dimensions = new Set(["d", "cx", "cy", "r", "x", "y", "x1", "y1", "x2", "y2",
  "width", "height", "rx", "ry", "points"]);

export function fallback(id, component) {
  const drawing = icons[names[id] ?? component];
  if (!drawing?.length) throw new Error("Add a Lucide fallback for " + id);
  const markup = drawing.map(([tag, props]) => {
    if (!shapes.has(tag)) throw new Error("Unexpected shape for " + id);
    const attrs = Object.entries(props).map(([key, value]) => {
      if (!dimensions.has(key) || !/^[a-z0-9 ,.e+-]+$/i.test(value)) {
        throw new Error("Unexpected geometry for " + id);
      }
      return `${key}="${value}"`;
    });
    return `<${tag} ${attrs.join(" ")} />`;
  }).join("");
  return {
    v: 1, id, name: component, category: "Lucide",
    svg: { outline: { markup: `<g fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">${markup}</g>`, mass: [] } },
    motion: { ms: 160, sound: [], outline: [] },
  };
}
