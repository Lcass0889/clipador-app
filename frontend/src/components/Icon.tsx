// Conjunto próprio de ícones (traço 1.75, grade de 24 px).
const PATHS = {
  panel: "M4 4h7v9H4z M13 4h7v5h-7z M13 11h7v9h-7z M4 15h7v5H4z",
  film: "M4 5h16v14H4z M8 5v14 M16 5v14 M4 9.5h4 M4 14.5h4 M16 9.5h4 M16 14.5h4",
  calendar: "M4 6h16v14H4z M4 10h16 M8 3v5 M16 3v5",
  send: "M21 3 10 14 M21 3l-7 18-4-7-7-4z",
  chart: "M4 20V4 M4 20h16 M8 16v-5 M12 16V8 M16 16v-3",
  search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14z M20 20l-4-4",
  folder: "M3 6h6l2 2h10v11H3z",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8z M4 20c0-3.5 3.6-6 8-6s8 2.5 8 6",
  tasks: "M9 6h11 M9 12h11 M9 18h11 M4 6h1 M4 12h1 M4 18h1",
  bell: "M6 17v-6a6 6 0 1 1 12 0v6l2 2H4z M10 21h4",
  sliders: "M4 7h10 M18 7h2 M4 17h4 M12 17h8 M14 7a2 2 0 1 0 4 0 2 2 0 0 0-4 0z M8 17a2 2 0 1 0 4 0 2 2 0 0 0-4 0z",
  plus: "M12 5v14 M5 12h14",
  x: "M6 6l12 12 M18 6 6 18",
  check: "M5 12.5l4.5 4.5L19 7.5",
  play: "M7 5l12 7-12 7z",
  record: "M12 20a8 8 0 1 0 0-16 8 8 0 0 0 0 16z M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z",
  flag: "M5 21V4 M5 4h11l-2 4 2 4H5",
  stop: "M7 7h10v10H7z",
  pause: "M8 5v14 M16 5v14",
  download: "M12 4v11 M7 11l5 5 5-5 M5 20h14",
  upload: "M12 16V5 M7 9l5-5 5 5 M5 20h14",
  trash: "M5 7h14 M10 7V4h4v3 M7 7l1 13h8l1-13",
  copy: "M9 9h11v11H9z M5 15V4h11",
  refresh: "M20 12a8 8 0 1 1-2.6-5.9 M20 4v5h-5",
  alert: "M12 4l9 16H3z M12 10v4 M12 17.5v.5",
  info: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z M12 11v6 M12 7.5v.5",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18z M12 7v5l3 2",
  edit: "M4 20l1-4L16 5l3 3L8 19z M14 7l3 3",
  scissors: "M6 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6z M8.5 7.5 20 19 M8.5 16.5 20 5",
  external: "M14 4h6v6 M20 4l-9 9 M18 14v6H4V6h6",
  "chevron-left": "M15 5l-7 7 7 7",
  "chevron-right": "M9 5l7 7-7 7",
  "chevron-down": "M5 9l7 7 7-7",
  logout: "M10 4H5v16h5 M14 8l4 4-4 4 M18 12H9",
  music: "M9 18V5l11-2v13 M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0z M20 16a3 3 0 1 1-6 0 3 3 0 0 1 6 0z",
  image: "M4 5h16v14H4z M4 16l5-5 4 4 3-3 4 4",
  eye: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6z",
  menu: "M4 7h16 M4 12h16 M4 17h16",
  link: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1 M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1",
  layers: "M12 4l9 5-9 5-9-5z M3 14l9 5 9-5",
  undo: "M4 9h10a5 5 0 0 1 0 10H8 M8 5 4 9l4 4",
  frame: "M4 8V4h4 M16 4h4v4 M20 16v4h-4 M8 20H4v-4",
  captions: "M3 6h18v12H3z M7 11h4 M13 11h4 M7 14.5h7",
  spark: "M12 3v5 M12 16v5 M3 12h5 M16 12h5 M6 6l3 3 M15 15l3 3 M18 6l-3 3 M9 15l-3 3",
  volume: "M4 10v4h4l5 4V6l-5 4z M17 9a4 4 0 0 1 0 6",
  text: "M5 6h14 M12 6v13 M9 19h6",
  book: "M5 4h13v16H5z M9 4v16 M12 9h3",
  save: "M5 4h11l3 3v13H5z M8 4v5h7V4 M8 20v-6h8v6",
  keyboard: "M3 6h18v12H3z M7 10h.01 M11 10h.01 M15 10h.01 M7 14h10",
  "zoom-in": "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14z M20 20l-4-4 M8 11h6 M11 8v6",
  "zoom-out": "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14z M20 20l-4-4 M8 11h6",
  inbox: "M4 13l2.5-8h11l2.5 8v6H4z M4 13h5l1 2h4l1-2h5",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 18, className }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg
      className={className ? `icon ${className}` : "icon"}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
