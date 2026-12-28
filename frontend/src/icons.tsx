import type { FC, SVGProps } from 'react'
import type { LoginMethod } from './api'

type IconProps = SVGProps<SVGSVGElement>

/** Inline SVG rather than an icon package: six glyphs is not worth a dependency, and
 *  `currentColor` lets each call site keep its own text colour. */
const base = (props: IconProps) => ({
  viewBox: '0 0 24 24',
  'aria-hidden': true,
  focusable: false,
  ...props,
  className: `w-4 h-4 ${props.className ?? ''}`.trim(),
})

const GitHubIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="currentColor">
    <path d="M12 2C6.48 2 2 6.58 2 12.23c0 4.52 2.87 8.35 6.84 9.7.5.1.68-.22.68-.49v-1.7c-2.78.62-3.37-1.37-3.37-1.37-.45-1.18-1.11-1.5-1.11-1.5-.91-.64.07-.63.07-.63 1 .07 1.53 1.06 1.53 1.06.9 1.57 2.34 1.12 2.91.85.09-.66.35-1.12.63-1.38-2.22-.26-4.56-1.14-4.56-5.06 0-1.12.39-2.03 1.03-2.75-.1-.26-.45-1.3.1-2.7 0 0 .83-.27 2.75 1.05a9.35 9.35 0 0 1 2.5-.34c.85 0 1.71.12 2.5.34 1.91-1.32 2.75-1.05 2.75-1.05.55 1.4.2 2.44.1 2.7.64.72 1.03 1.63 1.03 2.75 0 3.93-2.35 4.8-4.57 5.06.36.32.68.94.68 1.9v2.81c0 .27.18.6.69.49A10.06 10.06 0 0 0 22 12.23C22 6.58 17.52 2 12 2Z" />
  </svg>
)

const KeyIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <circle cx="8" cy="8" r="4" />
    <path d="M11 11l9 9M17 17l2-2M14.5 14.5l2-2" />
  </svg>
)

/** LinuxDO has no official mark, so it gets a letter badge. */
const LinuxDoIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <rect x="3" y="3" width="18" height="18" rx="5" />
    <path d="M9.5 7.5v9h5" />
  </svg>
)

const TokenIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d="M13.5 3.5 3.5 13.5l7 7 10-10v-7z" />
    <circle cx="16.5" cy="7.5" r="1.6" />
  </svg>
)

const SessionIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <rect x="2.5" y="5" width="19" height="14" rx="3" />
    <circle cx="8.5" cy="11.5" r="2" />
    <path d="M5.5 16c.7-1.3 1.8-2 3-2s2.3.7 3 2M14.5 10h4M14.5 13.5h4" />
  </svg>
)

export const SearchIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <circle cx="10.5" cy="10.5" r="6.5" />
    <path d="M15.5 15.5 21 21" />
  </svg>
)

export const CalendarCheckIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.9} strokeLinecap="round" strokeLinejoin="round">
    <rect x="3" y="4.5" width="18" height="17" rx="4" />
    <path d="M7.5 2.5v4M16.5 2.5v4M3 9.5h18M8.5 15l2.25 2.25L15.5 12.5" />
  </svg>
)

export const ChevronDownIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
    <path d="m6 9 6 6 6-6" />
  </svg>
)

export const BatchAddIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d="M4 5h10M4 11h10M4 17h6" />
    <path d="M18 14v7M14.5 17.5h7" />
  </svg>
)

export const EyeIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d="M2.5 12s3.5-6 9.5-6 9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6Z" />
    <circle cx="12" cy="12" r="2.5" />
  </svg>
)

export const EyeOffIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d="m3 3 18 18M10.6 10.6a2 2 0 0 0 2.8 2.8M9.8 5.2A10.7 10.7 0 0 1 12 5c6 0 9.5 7 9.5 7a14 14 0 0 1-3.1 3.8M6.2 6.2C3.7 7.8 2.5 12 2.5 12s3.5 7 9.5 7c1.3 0 2.5-.3 3.5-.8" />
  </svg>
)

export const RefreshIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d="M20 11a8 8 0 0 0-14.9-4L3 10M3 4v6h6" />
    <path d="M4 13a8 8 0 0 0 14.9 4L21 14M21 20v-6h-6" />
  </svg>
)

export const BellIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d="M18 9a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4" />
  </svg>
)

export const ModelsIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d="m12 2 10 5-10 5L2 7l10-5ZM2 12l10 5 10-5M2 17l10 5 10-5" />
  </svg>
)

export const RenewalIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <circle cx="12" cy="12" r="9" />
    <path d="M12 7v5l3.5 2M8 2.8 5.5 5M16 2.8 18.5 5" />
  </svg>
)

export const LunaPotIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d="M6 8h12l-1 11H7L6 8Z" />
    <path d="M4 8h16M9 5h6M10 3h4M8 21h8" />
  </svg>
)

/** 亮暗切换用的一对。画的是「按下去会变成什么」，所以两者的语义不能互换。
 *  与面板其余图标同一套线条（stroke 1.8，圆头）。 */
export const SunIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <circle cx="12" cy="12" r="4.2" />
    <path d="M12 2.4v2.2M12 19.4v2.2M2.4 12h2.2M19.4 12h2.2M5.2 5.2l1.6 1.6M17.2 17.2l1.6 1.6M18.8 5.2l-1.6 1.6M6.8 17.2l-1.6 1.6" />
  </svg>
)

export const MoonIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d="M20.5 15.1A8.6 8.6 0 0 1 8.9 3.5a8.8 8.8 0 1 0 11.6 11.6Z" />
  </svg>
)

/** 跟随系统：一块显示器。用「设备」而不是「齿轮」—— 它表示的是听设备的，不是进设置。 */
export const MonitorIcon: FC<IconProps> = (props) => (
  <svg {...base(props)} fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <rect x="2.5" y="4" width="19" height="13" rx="2.5" />
    <path d="M9 20.5h6M12 17v3.5" />
  </svg>
)

/** All five methods must be here — `Record` type-errors on a missing key, which is the point. */
const LOGIN_METHOD_META: Record<LoginMethod, { label: string; Icon: FC<IconProps> }> = {
  password: { label: '密码', Icon: KeyIcon },
  access_token: { label: '访问令牌', Icon: TokenIcon },
  session: { label: '会话 Cookie', Icon: SessionIcon },
  linuxdo: { label: 'LinuxDO', Icon: LinuxDoIcon },
  github: { label: 'GitHub', Icon: GitHubIcon },
}

/** A method the panel has not heard of is still an account worth showing: fall back to its raw
 *  value instead of throwing on an undefined lookup, which would blank the whole table. Same
 *  tolerance the avatar palette has for an unknown colour slug. */
export const loginMethodMeta = (method: string) =>
  LOGIN_METHOD_META[method as LoginMethod] ?? { label: method, Icon: KeyIcon }
