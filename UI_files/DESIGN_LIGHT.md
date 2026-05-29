---
name: PenDrive Tracker Light
colors:
  surface: '#f7f9fb'
  surface-dim: '#d8dadc'
  surface-bright: '#f7f9fb'
  surface-container-lowest: '#ffffff'
  surface-container-low: '#f2f4f6'
  surface-container: '#eceef0'
  surface-container-high: '#e6e8ea'
  surface-container-highest: '#e0e3e5'
  on-surface: '#191c1e'
  on-surface-variant: '#464554'
  inverse-surface: '#2d3133'
  inverse-on-surface: '#eff1f3'
  outline: '#767586'
  outline-variant: '#c7c4d7'
  surface-tint: '#494bd6'
  primary: '#4648d4'
  on-primary: '#ffffff'
  primary-container: '#6063ee'
  on-primary-container: '#fffbff'
  inverse-primary: '#c0c1ff'
  secondary: '#565e74'
  on-secondary: '#ffffff'
  secondary-container: '#dae2fd'
  on-secondary-container: '#5c647a'
  tertiary: '#904900'
  on-tertiary: '#ffffff'
  tertiary-container: '#b55d00'
  on-tertiary-container: '#fffbff'
  error: '#ba1a1a'
  on-error: '#ffffff'
  error-container: '#ffdad6'
  on-error-container: '#93000a'
  primary-fixed: '#e1e0ff'
  primary-fixed-dim: '#c0c1ff'
  on-primary-fixed: '#07006c'
  on-primary-fixed-variant: '#2f2ebe'
  secondary-fixed: '#dae2fd'
  secondary-fixed-dim: '#bec6e0'
  on-secondary-fixed: '#131b2e'
  on-secondary-fixed-variant: '#3f465c'
  tertiary-fixed: '#ffdcc5'
  tertiary-fixed-dim: '#ffb783'
  on-tertiary-fixed: '#301400'
  on-tertiary-fixed-variant: '#703700'
  background: '#f7f9fb'
  on-background: '#191c1e'
  surface-variant: '#e0e3e5'
typography:
  headline-lg:
    fontFamily: Inter
    fontSize: 32px
    fontWeight: '700'
    lineHeight: 40px
    letterSpacing: -0.02em
  headline-lg-mobile:
    fontFamily: Inter
    fontSize: 24px
    fontWeight: '700'
    lineHeight: 32px
    letterSpacing: -0.01em
  headline-md:
    fontFamily: Inter
    fontSize: 20px
    fontWeight: '600'
    lineHeight: 28px
    letterSpacing: -0.01em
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
  label-md:
    fontFamily: Inter
    fontSize: 12px
    fontWeight: '600'
    lineHeight: 16px
    letterSpacing: 0.05em
  mono-sm:
    fontFamily: JetBrains Mono
    fontSize: 12px
    fontWeight: '400'
    lineHeight: 16px
rounded:
  sm: 0.25rem
  DEFAULT: 0.5rem
  md: 0.75rem
  lg: 1rem
  xl: 1.5rem
  full: 9999px
spacing:
  base: 4px
  xs: 4px
  sm: 8px
  md: 16px
  lg: 24px
  xl: 40px
  gutter: 16px
  margin: 24px
---

## Brand & Style

The design system is engineered for high-utility security hardware management. It balances the rigor of data encryption with a modern, approachable interface. The aesthetic is **Corporate / Modern**, leaning heavily into high-clarity minimalism to reduce cognitive load during critical security audits.

The target audience consists of IT administrators and security-conscious professionals who require a "source of truth" dashboard. The UI evokes a sense of **transparency, reliability, and precision**. By utilizing a high-contrast light mode, we prioritize legibility and a clean, organized workspace that feels less like a dense terminal and more like a professional productivity suite.

## Colors

The palette is built on a foundation of "Slate" neutrals to provide a sophisticated, cool-toned environment. 

- **Primary Accent**: Indigo (#6366F1) is used exclusively for primary actions, active states, and progress indicators.
- **Surface & Background**: We use a subtle layering of Slate-50 for the canvas and pure White for elevated surfaces (cards, modals).
- **Status Colors**: Adjusted for light-mode accessibility, these colors use a slightly higher saturation and darker value than their dark-mode counterparts to ensure they pass WCAG contrast ratios against white backgrounds.
- **Borders**: Slate-200 provides a crisp but non-intrusive structural definition between UI segments.

## Typography

This design system utilizes **Inter** for all functional UI elements, capitalizing on its tall x-height and exceptional readability at small sizes. 

- **Headlines**: Use Semi-Bold to Bold weights with tight letter-spacing to create a strong visual anchor.
- **Body**: Standard weight (400) is used for data descriptions and prose.
- **Labels**: Small, uppercase labels with increased letter spacing are used for table headers and technical metadata categories.
- **Technical Data**: For device IDs, hex codes, or file paths, the system introduces **JetBrains Mono** to distinguish raw data from UI labels.

## Layout & Spacing

The design system employs a **8px linear scale** to ensure consistent vertical rhythm. 

- **Grid Strategy**: A 12-column fluid grid for desktop, transitioning to a 4-column grid for mobile. 
- **Density**: Moderate. We use ample whitespace around data-heavy tables to prevent "spreadsheet fatigue."
- **Alignment**: Hard-left alignment for all technical data points to facilitate quick vertical scanning of device lists.
- **Gutters**: Fixed 16px gutters keep information separated without fragmenting the visual flow.

## Elevation & Depth

Hierarchy is established through **Tonal Layering** supplemented by soft ambient shadows. 

- **Level 0 (Background)**: Slate-50 (#F8FAFC). Used for the main application canvas.
- **Level 1 (Surface)**: White (#FFFFFF) with a 1px Slate-200 border. This is the primary container for cards and content blocks.
- **Level 2 (Popovers/Modals)**: White (#FFFFFF) with a soft, diffused shadow (0px 10px 15px -3px rgba(15, 23, 42, 0.08)).
- **Interactive States**: Upon hover, interactive elements should shift background color slightly (e.g., White to Slate-50) rather than increasing shadow depth, maintaining a flat, professional profile.

## Shapes

The design system utilizes **Rounded** corners (0.5rem / 8px) to soften the industrial nature of security software. 

- **Small Components**: Checkboxes and small tags use a 4px radius.
- **Standard Components**: Buttons, Input fields, and Cards use the 8px base radius.
- **Containers**: Large dashboard widgets or modals may scale up to 12px or 16px (rounded-xl) to emphasize containment and separation from the background.

## Components

- **Buttons**: Primary buttons use the Indigo accent with white text. Secondary buttons use a white fill with a Slate-200 border and Slate-900 text.
- **Status Chips**: Use a "Subtle Tint" approach. For example, a "Success" chip has a very light green background (e.g., 10% opacity) with a solid green text and border.
- **Input Fields**: White background with a 1px Slate-200 border. Upon focus, the border transitions to Indigo with a 2px outer "glow" using a 10% opacity Indigo tint.
- **Data Tables**: Remove vertical dividers. Use horizontal Slate-100 dividers only. The header row should have a Slate-50 background to anchor the columns.
- **Device Cards**: Feature a prominent icon area on the left. If a device is "Locked," the card border may transition from Slate-200 to a subtle Amber tint to indicate a warning state.
- **Checkboxes**: Use the Indigo primary color when checked, featuring a crisp white checkmark icon.