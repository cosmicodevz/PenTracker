---
name: PenDrive Tracker
colors:
  surface: '#13121b'
  surface-dim: '#13121b'
  surface-bright: '#393842'
  surface-container-lowest: '#0e0d16'
  surface-container-low: '#1b1b24'
  surface-container: '#1f1f28'
  surface-container-high: '#2a2933'
  surface-container-highest: '#35343e'
  on-surface: '#e4e1ee'
  on-surface-variant: '#c7c4d8'
  inverse-surface: '#e4e1ee'
  inverse-on-surface: '#302f39'
  outline: '#918fa1'
  outline-variant: '#464555'
  surface-tint: '#c4c0ff'
  primary: '#c4c0ff'
  on-primary: '#2000a4'
  primary-container: '#8781ff'
  on-primary-container: '#1b0091'
  inverse-primary: '#4f44e2'
  secondary: '#41eec2'
  on-secondary: '#00382b'
  secondary-container: '#00d1a7'
  on-secondary-container: '#005441'
  tertiary: '#ffb785'
  on-tertiary: '#502500'
  tertiary-container: '#db761f'
  on-tertiary-container: '#461f00'
  error: '#ffb4ab'
  on-error: '#690005'
  error-container: '#93000a'
  on-error-container: '#ffdad6'
  primary-fixed: '#e3dfff'
  primary-fixed-dim: '#c4c0ff'
  on-primary-fixed: '#100069'
  on-primary-fixed-variant: '#3622ca'
  secondary-fixed: '#55fcd0'
  secondary-fixed-dim: '#28dfb5'
  on-secondary-fixed: '#002118'
  on-secondary-fixed-variant: '#00513f'
  tertiary-fixed: '#ffdcc6'
  tertiary-fixed-dim: '#ffb785'
  on-tertiary-fixed: '#301400'
  on-tertiary-fixed-variant: '#713700'
  background: '#13121b'
  on-background: '#e4e1ee'
  surface-variant: '#35343e'
typography:
  display-lg:
    fontFamily: Inter
    fontSize: 32px
    fontWeight: '700'
    lineHeight: 40px
    letterSpacing: -0.02em
  headline-md:
    fontFamily: Inter
    fontSize: 24px
    fontWeight: '600'
    lineHeight: 32px
    letterSpacing: -0.01em
  headline-sm:
    fontFamily: Inter
    fontSize: 18px
    fontWeight: '600'
    lineHeight: 24px
  body-lg:
    fontFamily: Inter
    fontSize: 16px
    fontWeight: '400'
    lineHeight: 24px
  body-md:
    fontFamily: Inter
    fontSize: 14px
    fontWeight: '400'
    lineHeight: 20px
  body-sm:
    fontFamily: Inter
    fontSize: 12px
    fontWeight: '400'
    lineHeight: 16px
  data-mono:
    fontFamily: JetBrains Mono
    fontSize: 13px
    fontWeight: '500'
    lineHeight: 18px
    letterSpacing: -0.01em
  label-caps:
    fontFamily: Inter
    fontSize: 11px
    fontWeight: '700'
    lineHeight: 16px
    letterSpacing: 0.05em
rounded:
  sm: 0.25rem
  DEFAULT: 0.5rem
  md: 0.75rem
  lg: 1rem
  xl: 1.5rem
  full: 9999px
spacing:
  unit: 4px
  gutter: 16px
  margin-mobile: 16px
  margin-desktop: 24px
  max-width: 1440px
---

## Brand & Style
The design system is engineered for high-stakes Security Operations Centers (SOC) and hardware monitoring environments. It prioritizes rapid information processing, technical precision, and a "mission control" aesthetic. The personality is focused, authoritative, and sophisticated, catering to cybersecurity analysts who require long-term legibility during extended monitoring shifts.

The design style is **Corporate Modern with a Technical Edge**, drawing inspiration from developer-centric platforms like Linear and Vercel. It utilizes a deep-space dark mode to reduce eye strain, punctuated by high-vibrancy accents that signify status and urgency. Visual hierarchy is established through meticulous border work and tonal layering rather than aggressive shadows, maintaining a crisp, "glass-and-steel" digital finish.

## Colors
This design system operates exclusively in a dark-mode environment. The palette is anchored by a deep navy-black base that allows primary and secondary accents to pop with high functional contrast. 

- **Primary (#6c63ff):** Used for primary actions, active navigation states, and key interactive components.
- **Secondary (#00d4aa):** Used for secondary metrics, system health indicators, and "safe" USB connections.
- **Surface Tiers:** Depth is created by stepping up luminosity from the background base to elevated cards.
- **Semantic Colors:** Critical status updates use standard red/amber/green logic but are calibrated for maximum visibility against dark surfaces.

## Typography
Typography is split between functional UI text and technical data visualization. 

**Inter** is the workhorse for the interface, providing high legibility for menus, labels, and descriptions. Headlines use slightly tighter letter spacing and heavier weights to maintain a structured feel.

**JetBrains Mono** is reserved for technical data paths (e.g., `/dev/sdb1`), file names, hashes, and directional logs. This monospaced font ensures that complex strings of text are easily scannable and that characters are never ambiguous. Use `label-caps` for section headers and metadata titles to create a clear structural hierarchy.

## Layout & Spacing
The layout follows a **Strict 12-Column Fluid Grid** with a maximum container width of 1440px for desktop. Spacing is based on a 4px base unit to ensure mathematical harmony across components.

- **Desktop:** 24px outer margins, 16px gutters between cards.
- **Tablet:** 20px outer margins, 12px gutters.
- **Mobile:** 16px outer margins, 8px gutters; cards stack vertically.

The layout philosophy emphasizes "Density with Clarity." Use generous padding (20px - 24px) inside cards to prevent information overload, while maintaining tight spacing (4px - 8px) between related data points and their labels.

## Elevation & Depth
Depth is established through **Tonal Layering and Low-Contrast Outlines** rather than traditional drop shadows. This preserves the minimalist, flat aesthetic characteristic of modern SaaS platforms.

- **Level 0 (Background):** Base color `#0a0c12`.
- **Level 1 (Main Surface):** Card background `#111318` with a 1px solid border of `#2a2d3a`.
- **Level 2 (Hover/Active):** Elevated card background `#1a1d27` with a subtle outer glow of the primary color (low opacity, 5% max) when interacting.
- **Interlays:** Use a subtle gradient overlay (top-to-bottom, `#ffffff05` to `transparent`) on primary buttons to give them a tactile, slightly raised feel without breaking the dark-mode aesthetic.

## Shapes
The design system uses a **Rounded (Level 2)** shape language. This softens the technical nature of the dashboard, making it feel modern and approachable.

- **Default (8px):** Buttons, Input fields, Badges.
- **Large (12px - rounded-xl):** Main content cards, Modals, Popovers.
- **Full (Pill):** Status indicators, directional chips, and toggle switches.

## Components

### Buttons & Inputs
- **Primary Button:** Solid `#6c63ff` with white text. 8px corner radius.
- **Ghost Input:** `#111318` background, `#2a2d3a` border. Focus state changes border to `#6c63ff` with a 2px outer ring of 10% opacity.

### Badges & Chips
- **Operation Badges:** Small, uppercase labels with low-opacity backgrounds. 
  - *Copy:* Light Blue. *Move:* Purple. *Delete:* Red.
- **Directional Chips:** Mono-font text indicating data flow (e.g., `SYS ➔ USB`). Use a dark background with a border matching the flow status.

### Status Indicators
- **Pulsing Status:** Small 8px circles. For active transfers, use a CSS pulse animation on the secondary teal accent (`#00d4aa`).
- **Data Points:** Large numeric values in `headline-md` weight, always paired with a `label-caps` descriptor.

### Lists & Tables
- **Data Rows:** No vertical borders. Use 1px horizontal dividers in `#2a2d3a`. 
- **Hover State:** Row background changes to `#1a1d27` to indicate focus.

### Cards
- Standard cards use the `surface_card` fill. Use a specific "Header" area within cards with a darker sub-fill or a bottom-border to separate title from content.