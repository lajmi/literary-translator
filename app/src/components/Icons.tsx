/** Small inline SVG icons (no icon font or CDN). */
type P = { size?: number };

const svg = (size: number, children: React.ReactNode) => (
  <svg
    width={size}
    height={size}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth={1.8}
    strokeLinecap="round"
    strokeLinejoin="round"
    aria-hidden="true"
  >
    {children}
  </svg>
);

export const BookIcon = ({ size = 18 }: P) =>
  svg(size, <><path d="M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3z" /><path d="M5 17a3 3 0 0 1 3-3h11" /></>);
export const ColumnsIcon = ({ size = 18 }: P) =>
  svg(size, <><rect x="3" y="4" width="18" height="16" rx="2" /><path d="M12 4v16" /></>);
export const UsersIcon = ({ size = 18 }: P) =>
  svg(size, <><circle cx="9" cy="8" r="3.2" /><path d="M3.5 19a5.5 5.5 0 0 1 11 0" /><path d="M16 5.2a3 3 0 0 1 0 5.6M17.5 14a5 5 0 0 1 3 5" /></>);
export const GearIcon = ({ size = 18 }: P) =>
  svg(size, <><circle cx="12" cy="12" r="3" /><path d="M12 2v3M12 19v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M2 12h3M19 12h3M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1" /></>);
export const SearchIcon = ({ size = 16 }: P) =>
  svg(size, <><circle cx="11" cy="11" r="6.5" /><path d="m20 20-4.2-4.2" /></>);
export const UploadIcon = ({ size = 16 }: P) =>
  svg(size, <><path d="M12 15V4M7.5 8.5 12 4l4.5 4.5" /><path d="M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4" /></>);
export const PlusIcon = ({ size = 16 }: P) => svg(size, <path d="M12 5v14M5 12h14" />);
export const CheckIcon = ({ size = 14 }: P) => svg(size, <path d="m5 12.5 4.5 4.5L19 7.5" />);
export const RefreshIcon = ({ size = 14 }: P) =>
  svg(size, <><path d="M20 11a8 8 0 1 0-2.3 5.7" /><path d="M20 4v7h-7" /></>);
export const ImageIcon = ({ size = 14 }: P) =>
  svg(size, <><rect x="3" y="4" width="18" height="16" rx="2" /><circle cx="9" cy="10" r="2" /><path d="m21 16-5-5L5 20" /></>);
export const EditIcon = ({ size = 14 }: P) =>
  svg(size, <><path d="M4 20h4L19 9l-4-4L4 16z" /></>);
export const TrashIcon = ({ size = 14 }: P) =>
  svg(size, <><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3" /></>);
