import React from "react";

/**
 * Swarmunity Original Geometric Icon System ("Hex-Precision")
 *
 * Design language:
 * - 24x24 optical grid, 1.75px uniform stroke, rounded caps & joins
 * - Subtle hexagonal / telemetry micro-accents echoing the Swarmunity Hex-Core emblem
 * - 100% currentColor so icons adapt natively to Light, Dark, Undercover, and accent themes
 */

const PATHS = {
  // --- Brand, Swarm & Intelligence ---
  swarm: (
    <>
      <polygon points="12,2.5 20,7 20,17 12,21.5 4,17 4,7" fill="currentColor" fillOpacity="0.1" />
      <circle cx="12" cy="12" r="2.6" fill="currentColor" stroke="none" />
      <line x1="12" y1="5.2" x2="12" y2="9.4" />
      <line x1="17.8" y1="15.3" x2="14.2" y2="13.3" />
      <line x1="6.2" y1="15.3" x2="9.8" y2="13.3" />
    </>
  ),
  bolt: (
    <polygon
      points="13.2,2.5 5.2,13.3 11.4,13.3 10.4,21.5 18.8,10.7 12.6,10.7"
      fill="currentColor"
      fillOpacity="0.14"
    />
  ),
  sparkle: (
    <>
      <path
        d="M12 2.8 L14.1 9.1 L20.4 11.2 L14.1 13.3 L12 19.6 L9.9 13.3 L3.6 11.2 L9.9 9.1 Z"
        fill="currentColor"
        fillOpacity="0.12"
      />
      <circle cx="18.6" cy="5.2" r="1.2" fill="currentColor" stroke="none" />
    </>
  ),
  brain: (
    <>
      <polygon points="12,3 19.5,7.3 19.5,16.7 12,21 4.5,16.7 4.5,7.3" fill="currentColor" fillOpacity="0.08" />
      <circle cx="12" cy="8.2" r="1.3" fill="currentColor" stroke="none" />
      <circle cx="8.6" cy="14.4" r="1.3" fill="currentColor" stroke="none" />
      <circle cx="15.4" cy="14.4" r="1.3" fill="currentColor" stroke="none" />
      <path d="M12 9.5 V12.3 M12 12.3 L9.5 13.8 M12 12.3 L14.5 13.8" />
    </>
  ),
  orb: (
    <>
      <circle cx="12" cy="11.5" r="7.5" fill="currentColor" fillOpacity="0.08" />
      <polygon points="12,7.5 14.8,11.5 12,15.5 9.2,11.5" fill="currentColor" fillOpacity="0.22" />
      <path d="M7.5 21 H16.5" />
    </>
  ),
  bot: (
    <>
      <rect x="4" y="6.5" width="16" height="12.5" rx="3.5" fill="currentColor" fillOpacity="0.08" />
      <line x1="12" y1="3" x2="12" y2="6.5" />
      <circle cx="12" cy="2.6" r="1.1" fill="currentColor" stroke="none" />
      <circle cx="9.2" cy="12.8" r="1.25" fill="currentColor" stroke="none" />
      <circle cx="14.8" cy="12.8" r="1.25" fill="currentColor" stroke="none" />
    </>
  ),
  radar: (
    <>
      <circle cx="12" cy="12" r="8.8" />
      <circle cx="12" cy="12" r="4.6" strokeOpacity="0.65" />
      <line x1="12" y1="12" x2="18.2" y2="5.8" />
      <circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none" />
    </>
  ),
  network: (
    <>
      <circle cx="12" cy="12" r="8.8" />
      <ellipse cx="12" cy="12" rx="3.8" ry="8.8" />
      <line x1="3.4" y1="12" x2="20.6" y2="12" />
    </>
  ),
  plug: (
    <>
      <path d="M9 3.5 V7.5 M15 3.5 V7.5" />
      <path d="M6.5 7.5 H17.5 V11.2 C17.5 14.3 15 16.8 12 16.8 C9 16.8 6.5 14.3 6.5 11.2 Z" fill="currentColor" fillOpacity="0.1" />
      <line x1="12" y1="16.8" x2="12" y2="21" />
    </>
  ),
  branch: (
    <>
      <circle cx="6.5" cy="6" r="2.2" />
      <circle cx="17.5" cy="8.5" r="2.2" />
      <circle cx="6.5" cy="18" r="2.2" />
      <line x1="6.5" y1="8.2" x2="6.5" y2="15.8" />
      <path d="M17.5 10.7 C17.5 14.4 13.5 15.5 6.5 15.5" />
    </>
  ),
  layers: (
    <>
      <polygon points="12,3.5 21,8 12,12.5 3,8" fill="currentColor" fillOpacity="0.12" />
      <polyline points="3,12.3 12,16.8 21,12.3" />
      <polyline points="3,16.5 12,21 21,16.5" />
    </>
  ),
  rocket: (
    <>
      <path d="M14.5 4.2 C17.5 3.4 20 3.6 20.4 4 C20.8 4.4 20.6 7 19.8 10 C18.8 13.4 15.8 16.4 12.2 17.8 L6.2 11.8 C7.6 8.2 10.6 5.2 14.5 4.2 Z" fill="currentColor" fillOpacity="0.1" />
      <circle cx="14.8" cy="9.2" r="1.35" fill="currentColor" stroke="none" />
      <path d="M6.2 11.8 L3.6 13.2 L6.5 16.1 M12.2 17.8 L10.8 20.4 L7.9 17.5" />
      <path d="M4 20 L6.8 17.2" />
    </>
  ),

  // --- Core Navigation & Controls ---
  close: (
    <>
      <line x1="6.5" y1="6.5" x2="17.5" y2="17.5" />
      <line x1="17.5" y1="6.5" x2="6.5" y2="17.5" />
    </>
  ),
  check: <polyline points="4.5,12.5 9.6,17.6 19.5,6.8" />,
  "check-circle": (
    <>
      <circle cx="12" cy="12" r="8.8" fill="currentColor" fillOpacity="0.08" />
      <polyline points="8.3,12.2 10.9,14.8 16.1,9.3" />
    </>
  ),
  "x-circle": (
    <>
      <circle cx="12" cy="12" r="8.8" fill="currentColor" fillOpacity="0.08" />
      <line x1="9" y1="9" x2="15" y2="15" />
      <line x1="15" y1="9" x2="9" y2="15" />
    </>
  ),
  plus: (
    <>
      <line x1="12" y1="5" x2="12" y2="19" />
      <line x1="5" y1="12" x2="19" y2="12" />
    </>
  ),
  refresh: (
    <>
      <path d="M20 11 A8 8 0 0 0 6.2 6.2 L4 8.4" />
      <polyline points="4,4.2 4,8.4 8.2,8.4" />
      <path d="M4 13 A8 8 0 0 0 17.8 17.8 L20 15.6" />
      <polyline points="20,19.8 20,15.6 15.8,15.6" />
    </>
  ),
  repeat: (
    <>
      <polyline points="17,3.5 20.5,7 17,10.5" />
      <path d="M4 11.5 V9.5 A2.5 2.5 0 0 1 6.5 7 H20.5" />
      <polyline points="7,20.5 3.5,17 7,13.5" />
      <path d="M20 12.5 V14.5 A2.5 2.5 0 0 1 17.5 17 H3.5" />
    </>
  ),
  send: (
    <polygon points="20.5,4 3.5,10.8 10.5,13.5 13.2,20.5" fill="currentColor" fillOpacity="0.12" />
  ),
  download: (
    <>
      <path d="M12 4 V15" />
      <polyline points="7.5,10.8 12,15.3 16.5,10.8" />
      <path d="M4.5 18.5 V19.5 A1 1 0 0 0 5.5 20.5 H18.5 A1 1 0 0 0 19.5 19.5 V18.5" />
    </>
  ),
  upload: (
    <>
      <path d="M12 15.5 V4.5" />
      <polyline points="7.5,8.7 12,4.2 16.5,8.7" />
      <path d="M4.5 18.5 V19.5 A1 1 0 0 0 5.5 20.5 H18.5 A1 1 0 0 0 19.5 19.5 V18.5" />
    </>
  ),
  external: (
    <>
      <path d="M14 4.5 H19.5 V10" />
      <line x1="10.5" y1="13.5" x2="19.5" y2="4.5" />
      <path d="M18.5 14 V18.5 A1.5 1.5 0 0 1 17 20 H5.5 A1.5 1.5 0 0 1 4 18.5 V7 A1.5 1.5 0 0 1 5.5 5.5 H10" />
    </>
  ),
  copy: (
    <>
      <rect x="8.5" y="8.5" width="11" height="11.5" rx="2" fill="currentColor" fillOpacity="0.08" />
      <path d="M5.5 15.5 H5 A1.5 1.5 0 0 1 3.5 14 V5 A1.5 1.5 0 0 1 5 3.5 H14 A1.5 1.5 0 0 1 15.5 5 V5.5" />
    </>
  ),
  edit: (
    <>
      <path d="M15.8 4.4 L19.6 8.2 L8.8 19 H5 V15.2 Z" fill="currentColor" fillOpacity="0.1" />
      <line x1="13.5" y1="6.7" x2="17.3" y2="10.5" />
    </>
  ),
  trash: (
    <>
      <path d="M4.5 6.8 H19.5" />
      <path d="M9.2 6.8 V4.8 A1.2 1.2 0 0 1 10.4 3.6 H13.6 A1.2 1.2 0 0 1 14.8 4.8 V6.8" />
      <path d="M6.5 6.8 L7.4 19.2 A1.5 1.5 0 0 0 8.9 20.5 H15.1 A1.5 1.5 0 0 0 16.6 19.2 L17.5 6.8" />
      <line x1="10.2" y1="10.8" x2="10.2" y2="16.4" />
      <line x1="13.8" y1="10.8" x2="13.8" y2="16.4" />
    </>
  ),
  save: (
    <>
      <path d="M5 4 H16.5 L20 7.5 V19 A1.5 1.5 0 0 1 18.5 20.5 H5.5 A1.5 1.5 0 0 1 4 19 V5.5 A1.5 1.5 0 0 1 5.5 4 Z" fill="currentColor" fillOpacity="0.08" />
      <path d="M8 4 V9 H15 V4" />
      <rect x="7.8" y="13.5" width="8.4" height="7" rx="1" />
    </>
  ),
  pin: (
    <>
      <path d="M14.5 4 L20 9.5 L17 11.2 L14.5 15 L12.8 17.5 L6.5 11.2 L9 9.5 L12.8 7 Z" fill="currentColor" fillOpacity="0.12" />
      <line x1="9.6" y1="14.4" x2="4.2" y2="19.8" />
    </>
  ),
  settings: (
    <>
      <polygon points="12,3.2 19.4,7.6 19.4,16.4 12,20.8 4.6,16.4 4.6,7.6" fill="currentColor" fillOpacity="0.08" />
      <circle cx="12" cy="12" r="3" />
    </>
  ),
  sliders: (
    <>
      <line x1="4" y1="7" x2="20" y2="7" />
      <circle cx="9" cy="7" r="2" fill="currentColor" />
      <line x1="4" y1="12" x2="20" y2="12" />
      <circle cx="15.5" cy="12" r="2" fill="currentColor" />
      <line x1="4" y1="17" x2="20" y2="17" />
      <circle cx="10.5" cy="17" r="2" fill="currentColor" />
    </>
  ),
  eye: (
    <>
      <path d="M2.6 12 C5.2 7.2 8.4 5.5 12 5.5 C15.6 5.5 18.8 7.2 21.4 12 C18.8 16.8 15.6 18.5 12 18.5 C8.4 18.5 5.2 16.8 2.6 12 Z" fill="currentColor" fillOpacity="0.08" />
      <circle cx="12" cy="12" r="2.7" />
    </>
  ),
  "eye-off": (
    <>
      <path d="M3 12 C5.5 7.5 8.5 5.8 12 5.8 C13.8 5.8 15.4 6.3 17 7.3" />
      <path d="M21 12 C18.6 16.4 15.5 18.2 12 18.2 C9.8 18.2 7.8 17.5 6 16.1" />
      <line x1="4" y1="4" x2="20" y2="20" />
    </>
  ),
  book: (
    <>
      <path d="M4.5 5.5 C4.5 4.5 5.4 4 6.5 4 H19.5 V19.5 H6.5 C5.4 19.5 4.5 18.8 4.5 17.8 Z" fill="currentColor" fillOpacity="0.08" />
      <path d="M4.5 16.8 C4.5 15.8 5.4 15.2 6.5 15.2 H19.5" />
      <line x1="8.5" y1="8.2" x2="15.5" y2="8.2" />
      <line x1="8.5" y1="11.4" x2="13.5" y2="11.4" />
    </>
  ),
  list: (
    <>
      <line x1="8.5" y1="6.5" x2="19.5" y2="6.5" />
      <line x1="8.5" y1="12" x2="19.5" y2="12" />
      <line x1="8.5" y1="17.5" x2="19.5" y2="17.5" />
      <circle cx="5" cy="6.5" r="1.1" fill="currentColor" stroke="none" />
      <circle cx="5" cy="12" r="1.1" fill="currentColor" stroke="none" />
      <circle cx="5" cy="17.5" r="1.1" fill="currentColor" stroke="none" />
    </>
  ),
  package: (
    <>
      <polygon points="12,3 20,7.4 20,16.6 12,21 4,16.6 4,7.4" fill="currentColor" fillOpacity="0.08" />
      <polyline points="4.3,7.6 12,12 19.7,7.6" />
      <line x1="12" y1="12" x2="12" y2="20.8" />
    </>
  ),
  home: (
    <>
      <path d="M4 11.2 L12 4.2 L20 11.2 V19.2 A1.3 1.3 0 0 1 18.7 20.5 H5.3 A1.3 1.3 0 0 1 4 19.2 Z" fill="currentColor" fillOpacity="0.08" />
      <path d="M9.5 20.5 V14.2 H14.5 V20.5" />
    </>
  ),
  logout: (
    <>
      <path d="M10 4.5 H6 A1.5 1.5 0 0 0 4.5 6 V18 A1.5 1.5 0 0 0 6 19.5 H10" />
      <polyline points="14.5,8 19.5,12 14.5,16" />
      <line x1="19" y1="12" x2="9.5" y2="12" />
    </>
  ),
  briefcase: (
    <>
      <rect x="3.5" y="7.5" width="17" height="12" rx="2.2" fill="currentColor" fillOpacity="0.08" />
      <path d="M8.8 7.5 V5.6 A1.6 1.6 0 0 1 10.4 4 H13.6 A1.6 1.6 0 0 1 15.2 5.6 V7.5" />
      <path d="M3.5 12.2 H20.5" />
    </>
  ),

  // --- Communication, Voice & Identity ---
  mail: (
    <>
      <rect x="3.5" y="5.5" width="17" height="13" rx="2" fill="currentColor" fillOpacity="0.08" />
      <polyline points="4.2,6.5 12,12.8 19.8,6.5" />
    </>
  ),
  inbox: (
    <>
      <path d="M4 13.2 L6.2 5.5 H17.8 L20 13.2 V18.5 A1.5 1.5 0 0 1 18.5 20 H5.5 A1.5 1.5 0 0 1 4 18.5 Z" fill="currentColor" fillOpacity="0.08" />
      <path d="M4 13.2 H8.5 L10 15.6 H14 L15.5 13.2 H20" />
    </>
  ),
  chat: (
    <path
      d="M4.5 6.5 A2 2 0 0 1 6.5 4.5 H17.5 A2 2 0 0 1 19.5 6.5 V14.5 A2 2 0 0 1 17.5 16.5 H9.5 L5 20 V16.5 C4.7 16.3 4.5 15.6 4.5 14.5 Z"
      fill="currentColor"
      fillOpacity="0.08"
    />
  ),
  users: (
    <>
      <circle cx="9.2" cy="8.2" r="3" />
      <path d="M3.5 19 C3.8 15.5 6.1 13.8 9.2 13.8 C12.3 13.8 14.6 15.5 14.9 19" />
      <circle cx="16.3" cy="9.2" r="2.3" />
      <path d="M16.5 14.2 C18.7 14.4 20.3 15.9 20.6 18.8" />
    </>
  ),
  user: (
    <>
      <circle cx="12" cy="8.2" r="3.4" fill="currentColor" fillOpacity="0.1" />
      <path d="M5 19.4 C5.6 15.7 8.3 13.8 12 13.8 C15.7 13.8 18.4 15.7 19 19.4" />
    </>
  ),
  bell: (
    <>
      <path d="M6.5 10.5 A5.5 5.5 0 0 1 17.5 10.5 C17.5 14.2 19 15.8 19.6 16.8 H4.4 C5 15.8 6.5 14.2 6.5 10.5 Z" fill="currentColor" fillOpacity="0.1" />
      <path d="M10 19.4 A2.2 2.2 0 0 0 14 19.4" />
    </>
  ),
  "bell-off": (
    <>
      <path d="M8.4 6.4 A5.5 5.5 0 0 1 17.5 10.5 C17.5 12.2 17.9 13.6 18.4 14.6" />
      <path d="M6.5 10.5 C6.5 14.2 5 15.8 4.4 16.8 H15.8" />
      <path d="M10 19.4 A2.2 2.2 0 0 0 14 19.4" />
      <line x1="4" y1="4" x2="20" y2="20" />
    </>
  ),
  phone: (
    <path
      d="M6.8 4.5 H9.8 L11.2 8.4 L9.2 10 C10.3 12.2 11.8 13.7 14 14.8 L15.6 12.8 L19.5 14.2 V17.2 A2 2 0 0 1 17.4 19.2 C10.4 18.8 5.2 13.6 4.8 6.6 A2 2 0 0 1 6.8 4.5 Z"
      fill="currentColor"
      fillOpacity="0.1"
    />
  ),
  mic: (
    <>
      <rect x="8.8" y="3.5" width="6.4" height="10.2" rx="3.2" fill="currentColor" fillOpacity="0.12" />
      <path d="M5.8 11.2 A6.2 6.2 0 0 0 18.2 11.2" />
      <line x1="12" y1="17.4" x2="12" y2="20.6" />
      <line x1="8.8" y1="20.6" x2="15.2" y2="20.6" />
    </>
  ),
  volume: (
    <>
      <polygon points="4.5,9.5 8.8,9.5 13.5,5.5 13.5,18.5 8.8,14.5 4.5,14.5" fill="currentColor" fillOpacity="0.12" />
      <path d="M16.5 9.2 A4.2 4.2 0 0 1 16.5 14.8" />
      <path d="M18.8 6.8 A7.5 7.5 0 0 1 18.8 17.2" />
    </>
  ),
  headphones: (
    <>
      <path d="M4.5 13.5 V12 A7.5 7.5 0 0 1 19.5 12 V13.5" />
      <rect x="3.5" y="13.2" width="3.6" height="6" rx="1.6" fill="currentColor" fillOpacity="0.14" />
      <rect x="16.9" y="13.2" width="3.6" height="6" rx="1.6" fill="currentColor" fillOpacity="0.14" />
    </>
  ),
  hand: (
    <>
      <path d="M8.5 12.5 V5.8 A1.2 1.2 0 0 1 10.9 5.8 V11 M10.9 10.5 V4.6 A1.2 1.2 0 0 1 13.3 4.6 V10.5 M13.3 10.5 V5.6 A1.2 1.2 0 0 1 15.7 5.6 V11.2 M15.7 11 V7.6 A1.2 1.2 0 0 1 18.1 7.6 V14.2 C18.1 17.7 15.5 20.2 12 20.2 C9.4 20.2 7.4 18.8 6.2 16.4 L4.5 12.8 A1.2 1.2 0 0 1 6.6 11.6 L8.5 14" fill="currentColor" fillOpacity="0.08" />
    </>
  ),
  type: (
    <>
      <polyline points="5,7 5,4.8 19,4.8 19,7" />
      <line x1="12" y1="4.8" x2="12" y2="19.2" />
      <line x1="9" y1="19.2" x2="15" y2="19.2" />
    </>
  ),
  glasses: (
    <>
      <rect x="3" y="9" width="7.2" height="5.8" rx="2.4" fill="currentColor" fillOpacity="0.12" />
      <rect x="13.8" y="9" width="7.2" height="5.8" rx="2.4" fill="currentColor" fillOpacity="0.12" />
      <path d="M10.2 11.4 H13.8" />
    </>
  ),
  mask: (
    <>
      <path d="M4.2 6.8 C6.8 5.2 17.2 5.2 19.8 6.8 V12.5 C19.8 16.5 16.2 19.5 12 20.2 C7.8 19.5 4.2 16.5 4.2 12.5 Z" fill="currentColor" fillOpacity="0.08" />
      <path d="M7.6 11.2 Q9.2 10 10.6 11.2 M13.4 11.2 Q14.8 10 16.4 11.2" />
      <path d="M9.4 15.2 Q12 17 14.6 15.2" />
    </>
  ),
  ghost: (
    <>
      <path d="M5.5 19.5 V10.5 A6.5 6.5 0 0 1 18.5 10.5 V19.5 L16 17.6 L13.8 19.5 L12 17.6 L10.2 19.5 L8 17.6 Z" fill="currentColor" fillOpacity="0.08" />
      <circle cx="9.6" cy="10.8" r="1.15" fill="currentColor" stroke="none" />
      <circle cx="14.4" cy="10.8" r="1.15" fill="currentColor" stroke="none" />
    </>
  ),

  // --- Media, Files & Devices ---
  folder: (
    <path
      d="M3.5 6.8 A1.6 1.6 0 0 1 5.1 5.2 H9.5 L11.5 7.4 H18.9 A1.6 1.6 0 0 1 20.5 9 V17.4 A1.6 1.6 0 0 1 18.9 19 H5.1 A1.6 1.6 0 0 1 3.5 17.4 Z"
      fill="currentColor"
      fillOpacity="0.1"
    />
  ),
  "folder-open": (
    <>
      <path d="M3.5 7.2 A1.5 1.5 0 0 1 5 5.7 H9.4 L11.2 7.6 H18 A1.5 1.5 0 0 1 19.5 9.1 V11" />
      <path d="M3.5 11 H20.5 L18.7 18.2 A1.4 1.4 0 0 1 17.3 19.2 H5.2 A1.4 1.4 0 0 1 3.8 18.2 Z" fill="currentColor" fillOpacity="0.1" />
    </>
  ),
  file: (
    <>
      <path d="M6 3.8 H14 L18.5 8.3 V19.2 A1.2 1.2 0 0 1 17.3 20.4 H6.7 A1.2 1.2 0 0 1 5.5 19.2 V5 A1.2 1.2 0 0 1 6.7 3.8 Z" fill="currentColor" fillOpacity="0.08" />
      <polyline points="13.8,3.8 13.8,8.5 18.5,8.5" />
    </>
  ),
  "file-text": (
    <>
      <path d="M6 3.8 H14 L18.5 8.3 V19.2 A1.2 1.2 0 0 1 17.3 20.4 H6.7 A1.2 1.2 0 0 1 5.5 19.2 V5 A1.2 1.2 0 0 1 6.7 3.8 Z" fill="currentColor" fillOpacity="0.08" />
      <polyline points="13.8,3.8 13.8,8.5 18.5,8.5" />
      <line x1="8.5" y1="12.6" x2="15.5" y2="12.6" />
      <line x1="8.5" y1="16" x2="13.5" y2="16" />
    </>
  ),
  image: (
    <>
      <rect x="3.5" y="4.5" width="17" height="15" rx="2.2" fill="currentColor" fillOpacity="0.08" />
      <circle cx="8.8" cy="9.2" r="1.4" fill="currentColor" stroke="none" />
      <polyline points="4.5,17.2 9.8,12 13.6,15.6 16.4,13 20,16.6" />
    </>
  ),
  video: (
    <>
      <rect x="3.5" y="5.5" width="13.5" height="13" rx="2.2" fill="currentColor" fillOpacity="0.08" />
      <polygon points="17,10.2 21,7.8 21,16.2 17,13.8" fill="currentColor" fillOpacity="0.14" />
    </>
  ),
  music: (
    <>
      <path d="M9.5 17.5 V6.2 L19 4.5 V15.8" />
      <circle cx="7.2" cy="17.5" r="2.3" fill="currentColor" fillOpacity="0.14" />
      <circle cx="16.7" cy="15.8" r="2.3" fill="currentColor" fillOpacity="0.14" />
    </>
  ),
  paperclip: (
    <path d="M18.2 11.4 L10.8 18.8 A4.2 4.2 0 0 1 4.9 12.9 L13.4 4.4 A2.8 2.8 0 0 1 17.4 8.4 L9.2 16.6 A1.4 1.4 0 0 1 7.2 14.6 L14.5 7.3" />
  ),
  monitor: (
    <>
      <rect x="3.5" y="4.5" width="17" height="11.5" rx="2" fill="currentColor" fillOpacity="0.08" />
      <line x1="9" y1="19.8" x2="15" y2="19.8" />
      <line x1="12" y1="16" x2="12" y2="19.8" />
    </>
  ),
  "remote-host": (
    <>
      <rect x="4.5" y="3.5" width="15" height="10.2" rx="1.8" fill="currentColor" fillOpacity="0.1" />
      <line x1="12" y1="13.7" x2="12" y2="18.2" />
      <line x1="3.5" y1="18.5" x2="20.5" y2="18.5" />
      <circle cx="12" cy="18.5" r="1.7" fill="currentColor" />
      <circle cx="5" cy="18.5" r="1.1" fill="currentColor" />
      <circle cx="19" cy="18.5" r="1.1" fill="currentColor" />
    </>
  ),
  laptop: (
    <>
      <rect x="5" y="5" width="14" height="10.5" rx="1.6" fill="currentColor" fillOpacity="0.08" />
      <path d="M2.8 18.5 H21.2 L19.6 15.5 H4.4 Z" />
    </>
  ),
  code: (
    <>
      <polyline points="8.5,7.5 3.8,12 8.5,16.5" />
      <polyline points="15.5,7.5 20.2,12 15.5,16.5" />
      <line x1="13.4" y1="5.5" x2="10.6" y2="18.5" />
    </>
  ),
  terminal: (
    <>
      <rect x="3.5" y="4.8" width="17" height="14.4" rx="2.2" fill="currentColor" fillOpacity="0.08" />
      <polyline points="7.5,9.5 10.6,12.2 7.5,14.8" />
      <line x1="12.5" y1="14.8" x2="16.5" y2="14.8" />
    </>
  ),
  sun: (
    <>
      <circle cx="12" cy="12" r="4" fill="currentColor" fillOpacity="0.14" />
      <path d="M12 3.2 V5.2 M12 18.8 V20.8 M3.2 12 H5.2 M18.8 12 H20.8 M5.8 5.8 L7.2 7.2 M16.8 16.8 L18.2 18.2 M18.2 5.8 L16.8 7.2 M7.2 16.8 L5.8 18.2" />
    </>
  ),
  moon: (
    <path
      d="M19.4 14.8 A7.6 7.6 0 0 1 9.2 4.6 A7.8 7.8 0 1 0 19.4 14.8 Z"
      fill="currentColor"
      fillOpacity="0.12"
    />
  ),
  flame: (
    <path
      d="M12.4 3.4 C15.2 6.8 18.2 9.4 18.2 13.8 A6.2 6.2 0 1 1 5.8 13.8 C5.8 11.4 7 9.4 8.5 8 C8.5 9.8 9.4 10.8 10.5 10.8 C10.2 8.2 11.2 5.4 12.4 3.4 Z"
      fill="currentColor"
      fillOpacity="0.12"
    />
  ),
  tag: (
    <>
      <path d="M4.2 12.2 V5.6 A1.4 1.4 0 0 1 5.6 4.2 H12.2 L19.8 11.8 A1.6 1.6 0 0 1 19.8 14 L14 19.8 A1.6 1.6 0 0 1 11.8 19.8 Z" fill="currentColor" fillOpacity="0.08" />
      <circle cx="8.6" cy="8.6" r="1.25" fill="currentColor" stroke="none" />
    </>
  ),
  wrench: (
    <path
      d="M14.8 6.2 A4.6 4.6 0 0 0 9.4 12.4 L4.6 17.2 A1.6 1.6 0 0 0 6.8 19.4 L11.6 14.6 A4.6 4.6 0 0 0 17.8 9.2 L15.2 11.8 L12.2 8.8 Z"
      fill="currentColor"
      fillOpacity="0.1"
    />
  ),
  feather: (
    <>
      <path d="M19.4 4.6 C14.5 4.8 9.8 8.2 7.2 13.4 L5.2 18.8 L10.6 16.8 C15.8 14.2 19.2 9.5 19.4 4.6 Z" fill="currentColor" fillOpacity="0.1" />
      <line x1="5.2" y1="18.8" x2="14.5" y2="9.5" />
    </>
  ),
  coffee: (
    <>
      <path d="M4.5 9.5 H16 V15.2 A4.2 4.2 0 0 1 11.8 19.4 H8.7 A4.2 4.2 0 0 1 4.5 15.2 Z" fill="currentColor" fillOpacity="0.1" />
      <path d="M16 10.5 H18.2 A2.3 2.3 0 0 1 18.2 15.1 H16" />
      <path d="M8 5.2 V6.8 M12 4.5 V6.8" />
    </>
  ),

  // --- States, Telemetry & Security ---
  hourglass: (
    <>
      <path d="M6.5 3.8 H17.5 M6.5 20.2 H17.5" />
      <path d="M7.5 3.8 V6.6 C7.5 9.2 10.2 10.8 12 12 C13.8 10.8 16.5 9.2 16.5 6.6 V3.8" fill="currentColor" fillOpacity="0.1" />
      <path d="M7.5 20.2 V17.4 C7.5 14.8 10.2 13.2 12 12 C13.8 13.2 16.5 14.8 16.5 17.4 V20.2" fill="currentColor" fillOpacity="0.1" />
    </>
  ),
  clock: (
    <>
      <circle cx="12" cy="12" r="8.8" fill="currentColor" fillOpacity="0.06" />
      <polyline points="12,7.2 12,12 15.4,13.8" />
    </>
  ),
  sleep: (
    <>
      <polyline points="5.5,7.2 11.2,7.2 5.5,13.2 11.2,13.2" />
      <polyline points="13.8,12.2 18.5,12.2 13.8,17.2 18.5,17.2" />
    </>
  ),
  stop: (
    <rect x="6" y="6" width="12" height="12" rx="2.4" fill="currentColor" fillOpacity="0.2" />
  ),
  pause: (
    <>
      <rect x="6.5" y="5.5" width="3.8" height="13" rx="1.2" fill="currentColor" fillOpacity="0.16" />
      <rect x="13.7" y="5.5" width="3.8" height="13" rx="1.2" fill="currentColor" fillOpacity="0.16" />
    </>
  ),
  play: (
    <polygon points="7.5,5.2 19.2,12 7.5,18.8" fill="currentColor" fillOpacity="0.18" />
  ),
  shield: (
    <path
      d="M12 3.2 L19.2 6.2 V11.8 C19.2 16.2 16 19.4 12 20.8 C8 19.4 4.8 16.2 4.8 11.8 V6.2 Z"
      fill="currentColor"
      fillOpacity="0.1"
    />
  ),
  lock: (
    <>
      <rect x="5" y="10.5" width="14" height="9.8" rx="2.2" fill="currentColor" fillOpacity="0.1" />
      <path d="M8.2 10.5 V7.8 A3.8 3.8 0 0 1 15.8 7.8 V10.5" />
      <circle cx="12" cy="15.4" r="1.2" fill="currentColor" stroke="none" />
    </>
  ),
  unlock: (
    <>
      <rect x="5" y="10.5" width="14" height="9.8" rx="2.2" fill="currentColor" fillOpacity="0.1" />
      <path d="M8.2 10.5 V7.8 A3.8 3.8 0 0 1 15.4 6.2" />
      <circle cx="12" cy="15.4" r="1.2" fill="currentColor" stroke="none" />
    </>
  ),
  key: (
    <>
      <circle cx="8.4" cy="14.2" r="3.8" fill="currentColor" fillOpacity="0.1" />
      <path d="M11.3 11.3 L19.2 4.8 M16.8 6.8 L19.2 9.2 M14.6 8.6 L16.6 10.6" />
    </>
  ),
  ban: (
    <>
      <circle cx="12" cy="12" r="8.8" />
      <line x1="5.8" y1="5.8" x2="18.2" y2="18.2" />
    </>
  ),
  alert: (
    <>
      <path d="M12 3.8 L20.6 19 A1.2 1.2 0 0 1 19.5 20.8 H4.5 A1.2 1.2 0 0 1 3.4 19 Z" fill="currentColor" fillOpacity="0.1" />
      <line x1="12" y1="9.6" x2="12" y2="14.4" />
      <circle cx="12" cy="17.4" r="1.05" fill="currentColor" stroke="none" />
    </>
  ),
  bulb: (
    <>
      <path d="M9.2 16.2 C7.4 14.8 6.4 12.8 6.4 10.5 A5.6 5.6 0 1 1 17.6 10.5 C17.6 12.8 16.6 14.8 14.8 16.2 H9.2 Z" fill="currentColor" fillOpacity="0.1" />
      <line x1="9.5" y1="19.2" x2="14.5" y2="19.2" />
      <line x1="10.4" y1="21.4" x2="13.6" y2="21.4" />
    </>
  ),
  chart: (
    <>
      <line x1="4" y1="19.8" x2="20" y2="19.8" />
      <rect x="5.5" y="12.5" width="3.2" height="7.3" rx="0.8" fill="currentColor" fillOpacity="0.18" />
      <rect x="10.4" y="8.2" width="3.2" height="11.6" rx="0.8" fill="currentColor" fillOpacity="0.18" />
      <rect x="15.3" y="4.5" width="3.2" height="15.3" rx="0.8" fill="currentColor" fillOpacity="0.18" />
    </>
  ),
  help: (
    <>
      <circle cx="12" cy="12" r="8.8" fill="currentColor" fillOpacity="0.06" />
      <path d="M9.6 9.4 A2.5 2.5 0 0 1 14.5 10.2 C14.5 12 12 12.4 12 14.2" />
      <circle cx="12" cy="17.2" r="1.05" fill="currentColor" stroke="none" />
    </>
  ),
  "check-box": (
    <>
      <rect x="4.2" y="4.2" width="15.6" height="15.6" rx="3" fill="currentColor" fillOpacity="0.12" />
      <polyline points="8.2,12.2 10.8,14.8 16,9.2" />
    </>
  ),
  square: (
    <rect x="4.2" y="4.2" width="15.6" height="15.6" rx="3" />
  ),
  "arrow-up": (
    <>
      <line x1="12" y1="19" x2="12" y2="5.5" />
      <polyline points="6.8,10.5 12,5.3 17.2,10.5" />
    </>
  ),
  "arrow-down": (
    <>
      <line x1="12" y1="5" x2="12" y2="18.5" />
      <polyline points="6.8,13.5 12,18.7 17.2,13.5" />
    </>
  ),
  slides: (
    <>
      <rect x="3.8" y="4.8" width="16.4" height="11" rx="1.8" fill="currentColor" fillOpacity="0.08" />
      <line x1="12" y1="15.8" x2="12" y2="20" />
      <line x1="8.5" y1="20" x2="15.5" y2="20" />
      <polygon points="10.5,8.3 14.8,10.3 10.5,12.3" fill="currentColor" stroke="none" />
    </>
  ),
  star: (
    <polygon
      points="12,3.4 14.6,8.8 20.6,9.6 16.2,13.8 17.3,19.8 12,16.9 6.7,19.8 7.8,13.8 3.4,9.6 9.4,8.8"
      fill="currentColor"
      fillOpacity="0.14"
    />
  ),
  contrast: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 3.5 A8.5 8.5 0 0 1 12 20.5 Z" fill="currentColor" fillOpacity="0.28" stroke="none" />
      <line x1="12" y1="3.5" x2="12" y2="20.5" />
    </>
  ),
  target: (
    <>
      <circle cx="12" cy="12" r="8.5" />
      <circle cx="12" cy="12" r="4.6" />
      <circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none" />
    </>
  ),
  link: (
    <>
      <path d="M10.2 13.8 L13.8 10.2" />
      <path d="M9.5 16.5 L7.4 18.6 A3.4 3.4 0 0 1 2.6 13.8 L4.7 11.7 A3.4 3.4 0 0 1 9.5 11.7" />
      <path d="M14.5 7.5 L16.6 5.4 A3.4 3.4 0 0 1 21.4 10.2 L19.3 12.3 A3.4 3.4 0 0 1 14.5 12.3" />
    </>
  ),
  "volume-off": (
    <>
      <polygon points="4.5,9.5 8.8,9.5 13.5,5.5 13.5,18.5 8.8,14.5 4.5,14.5" fill="currentColor" fillOpacity="0.1" />
      <line x1="16.5" y1="9.5" x2="21" y2="14.5" />
      <line x1="21" y1="9.5" x2="16.5" y2="14.5" />
    </>
  ),
  broom: (
    <>
      <line x1="14.5" y1="4" x2="9.8" y2="12.2" />
      <path d="M5.2 12.2 H15.2 L17.6 19.6 H3.6 Z" fill="currentColor" fillOpacity="0.1" />
      <line x1="8.2" y1="15.5" x2="7.5" y2="19.6" />
      <line x1="12.2" y1="15.5" x2="12.6" y2="19.6" />
    </>
  ),
  receipt: (
    <>
      <path d="M6 3.8 H18 V20.2 L15.5 18.6 L13.2 20.2 L10.8 18.6 L8.5 20.2 L6 18.6 Z" fill="currentColor" fillOpacity="0.08" />
      <line x1="9" y1="8.5" x2="15" y2="8.5" />
      <line x1="9" y1="12" x2="15" y2="12" />
      <line x1="9" y1="15.2" x2="12.8" y2="15.2" />
    </>
  ),
  building: (
    <>
      <path d="M4.5 19.8 H19.5" />
      <polygon points="12,4 20,8 4,8" fill="currentColor" fillOpacity="0.12" />
      <line x1="7" y1="8" x2="7" y2="19.8" />
      <line x1="12" y1="8" x2="12" y2="19.8" />
      <line x1="17" y1="8" x2="17" y2="19.8" />
    </>
  ),
  mountain: (
    <>
      <polygon points="3,19 10.2,6.5 14.5,14 16.8,10.8 21,19" fill="currentColor" fillOpacity="0.1" />
    </>
  ),
};

export function Icon({ name, size = 15, className = "", spin = false, style, ...rest }) {
  const glyph = PATHS[name] || PATHS.swarm;
  const cls = `ui-icon${spin ? " is-spin" : ""}${className ? ` ${className}` : ""}`;
  return (
    <svg
      className={cls}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      style={style}
      {...rest}
    >
      {glyph}
    </svg>
  );
}

/** Map legacy emoji tokens (e.g. from plugin/brand metadata or dynamic strings) to original icon names. */
export const EMOJI_TO_ICON = {
  "⚡": "bolt",
  "🐝": "swarm",
  "✨": "sparkle",
  "🧠": "brain",
  "🔮": "orb",
  "🤖": "bot",
  "📡": "radar",
  "🌐": "network",
  "🧩": "plug",
  "🔌": "plug",
  "🔀": "branch",
  "🚀": "rocket",
  "✕": "close",
  "✗": "close",
  "✓": "check",
  "🔄": "refresh",
  "🔁": "repeat",
  "📤": "upload",
  "📥": "download",
  "⬇": "download",
  "⬆": "upload",
  "📋": "copy",
  "✏️": "edit",
  "✎": "edit",
  "📝": "file-text",
  "🗑": "trash",
  "🗑️": "trash",
  "💾": "save",
  "📌": "pin",
  "⚙": "settings",
  "⚙️": "settings",
  "🎚": "sliders",
  "👁": "eye",
  "📚": "book",
  "📖": "book",
  "📜": "file-text",
  "📦": "package",
  "🏠": "home",
  "🚪": "logout",
  "💼": "briefcase",
  "✉️": "mail",
  "📨": "mail",
  "💬": "chat",
  "💭": "chat",
  "👥": "users",
  "👤": "user",
  "🔔": "bell",
  "🔕": "bell-off",
  "📞": "phone",
  "🎙": "mic",
  "🔊": "volume",
  "🎧": "headphones",
  "👂": "headphones",
  "✋": "hand",
  "👆": "hand",
  "👋": "hand",
  "🔤": "type",
  "🕶️": "glasses",
  "👓": "glasses",
  "🎭": "mask",
  "👻": "ghost",
  "📁": "folder",
  "📂": "folder-open",
  "📄": "file",
  "📕": "file-text",
  "🖼": "image",
  "🎬": "video",
  "📽": "slides",
  "🎵": "music",
  "📎": "paperclip",
  "🖥️": "monitor",
  "💻": "laptop",
  "☀️": "sun",
  "🌙": "moon",
  "🔥": "flame",
  "🏷️": "tag",
  "🛠": "wrench",
  "🪶": "feather",
  "☕": "coffee",
  "⏳": "hourglass",
  "🕒": "clock",
  "💤": "sleep",
  "⏹": "stop",
  "⏸️": "pause",
  "🛡️": "shield",
  "🔒": "lock",
  "🔓": "unlock",
  "🔐": "key",
  "🚫": "ban",
  "⚠": "alert",
  "⚠️": "alert",
  "💡": "bulb",
  "📊": "chart",
  "❓": "help",
  "☑": "check-box",
  "☐": "square",
  "✅": "check-circle",
  "➕": "plus",
  "⭐": "star",
  "🌓": "contrast",
  "🎯": "target",
  "🏔": "mountain",
  "🏛": "building",
  "🏛️": "building",
  "📩": "inbox",
  "🔇": "volume-off",
  "🔗": "link",
  "🗂": "folder",
  "🧑": "user",
  "🧹": "broom",
  "🧾": "receipt",
};

const LEADING_EMOJI_RE = /^([\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{2300}-\u{23FF}\u{2B00}-\u{2BFF}]\uFE0F?)\s*/u;
const ANY_EMOJI_RE = /[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{2300}-\u{23FF}\u{2B00}-\u{2BFF}]\uFE0F?/gu;

/** Strip decorative emojis from plain-text strings (e.g. toast notifications, native title tooltips). */
export function stripUiEmoji(text) {
  return String(text || "")
    .replace(ANY_EMOJI_RE, "")
    .replace(/\s{2,}/g, " ")
    .trim();
}

/**
 * Render a label string that may begin with a legacy emoji (e.g. brand railTag or plugin title)
 * as a crisp Swarmunity SVG <Icon /> + clean text.
 */
export function IconText({ text, icon, size = 14, className = "" }) {
  const raw = String(text || "");
  let resolved = icon || "";
  let clean = raw;
  const m = raw.match(LEADING_EMOJI_RE);
  if (m) {
    if (!resolved) resolved = EMOJI_TO_ICON[m[1]] || EMOJI_TO_ICON[m[1].replace(/\uFE0F$/, "")] || "";
    clean = raw.slice(m[0].length);
  }
  if (!resolved) return <>{clean}</>;
  return (
    <span className={`ui-inline${className ? ` ${className}` : ""}`}>
      <Icon name={resolved} size={size} />
      {clean ? <span>{clean}</span> : null}
    </span>
  );
}

/** Resolve original icon name for file attachments by filename/MIME. */
export function fileTypeIconName(name = "", mime = "") {
  const n = String(name || "").toLowerCase();
  const m = String(mime || "").toLowerCase();
  if (/\.(xlsx|xls|csv|tsv|ods)$/i.test(n) || m.includes("spreadsheet") || m.includes("excel")) return "chart";
  if (/\.pdf$/i.test(n) || m === "application/pdf") return "file-text";
  if (/\.(docx|doc|odt|rtf|md|txt)$/i.test(n) || m.includes("word")) return "file-text";
  if (/\.(pptx|ppt|odp)$/i.test(n) || m.includes("presentation") || m.includes("powerpoint")) return "slides";
  if (/\.(zip|tar|gz|tgz|7z|rar|bz2|xz)$/i.test(n) || m.includes("zip") || m.includes("archive")) return "package";
  if (/\.(mp3|wav|m4a|flac|ogg|aac|opus)$/i.test(n) || m.startsWith("audio/")) return "music";
  if (/\.(mp4|webm|mov|mkv|avi)$/i.test(n) || m.startsWith("video/")) return "video";
  if (/\.(png|jpg|jpeg|webp|gif|svg|exr|hdr)$/i.test(n) || m.startsWith("image/")) return "image";
  if (/\.(py|js|jsx|ts|tsx|json|yaml|yml|toml|html|css|sql|sh|ps1|bat|c|cpp|h|rs|go|java)$/i.test(n)) return "code";
  return "file";
}
