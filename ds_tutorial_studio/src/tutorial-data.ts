export type RoleTrack = 'ALL' | 'EMPLOYEE' | 'MANAGER' | 'ADMIN';

export interface TutorialBeatSpec {
  id: string;
  consequenceAlert: string;
  narration: string;
  highlights: string[];
  fallbackFrames: number;
}

export interface TutorialChapterSpec {
  id: string;
  number: string;
  role: 'EMPLOYEE' | 'MANAGER' | 'ADMIN';
  roleLabel: string;
  title: string;
  subtitle: string;
  highlights: string[];
  consequenceAlert: string;
  narration: string;
  fallbackFrames: number;
  beats?: TutorialBeatSpec[];
}

export const TUTORIAL_CHAPTERS: TutorialChapterSpec[] = [
  {
    id: '01_login_themes',
    number: '01',
    role: 'EMPLOYEE',
    roleLabel: 'ALL ROLES · WORKSPACE & SETTINGS',
    title: 'Login, Navigation, Themes & Settings Access',
    subtitle: 'Work email auth, top navbar modules, 4 themes, streak flame, sounds & profile settings',
    highlights: ['7-Day Session Auth', '4 Live Themes', 'Top-Right Avatar -> Settings'],
    consequenceAlert: 'Every click inside this bar updates live firm accountability & personal settings.',
    narration:
      'Sign in with your work email and password. Switch modules via My Tasks, Client Deliverables, and Leave Applications — and click your initials pill on the right anytime for Settings & Profile.',
    fallbackFrames: 650,
    beats: [
      {
        id: '01a_login',
        consequenceAlert: '7-day persistent work session per employee account',
        narration:
          'First, sign in with your work email and password, verify your password with the eye icon if needed, and click Sign In to Workspace.',
        highlights: ['Work Email Login', 'Show/Hide Password'],
        fallbackFrames: 280,
      },
      {
        id: '01b_themes_settings',
        consequenceAlert: 'Top-right initials badge opens Settings, Password, Phone & Sign Out',
        narration:
          'Switch tabs across My Tasks, Client Deliverables, and Leave Applications. Pick Lilac, Victorian, Gothic, or Digital themes, track your streak flame, and click your initials badge on the top right for Settings.',
        highlights: ['4 Workspace Themes', 'Settings & Profile'],
        fallbackFrames: 420,
      },
    ],
  },
  {
    id: '02_employee_attendance',
    number: '02',
    role: 'EMPLOYEE',
    roleLabel: 'EMPLOYEE · ATTENDANCE POS & PAYROLL RULES',
    title: 'Check-In, Check-Out, 10:30 AM Cutoff & Geofence Modals',
    subtitle: 'Every attendance click or miss directly impacts your monthly working days & deductions',
    highlights: ['>10:30 AM IST = Half Day (Max 4 Paid)', 'Skip Check-In = Auto-Marked Leave', '>500m GPS = Reason & Flag'],
    consequenceAlert: 'CRITICAL: Past 4 late days, skipped workdays, or unclosed prior shifts trigger locks & unpaid deductions.',
    narration:
      'Check in before 10:30 AM IST. Late arrivals mark Half Days (max 4 paid/month), skipped workdays mark Auto-Leave, and >500m HQ offsets or checkout drift log reasons.',
    fallbackFrames: 1200,
    beats: [
      {
        id: '02a_attendance_rules',
        consequenceAlert: 'CRITICAL: >10:30 AM IST = Half Day (4 Paid Max) · Skip Workday = Auto-Leave',
        narration:
          'Pick Office or WFH, allow GPS, and check in before 10:30 AM IST. Checking in after 10:30 marks a Half Day (max 4 paid/month before unpaid deductions); skipping a workday excluding Sundays triggers Auto-Leave.',
        highlights: ['Before 10:30 AM IST', '4 Paid Half Days Max'],
        fallbackFrames: 480,
      },
      {
        id: '02b_geofence_modal',
        consequenceAlert: 'Checking in as Office >500m from HQ flags Outside Office Geofence in Admin Report',
        narration:
          'Selecting Office more than 500 meters away from HQ opens the Outside Office Geofence modal with your exact distance and requires a reason before confirming Check-In.',
        highlights: ['500m Office Geofence', 'Mandatory Audit Reason'],
        fallbackFrames: 330,
      },
      {
        id: '02c_checkout_mismatch',
        consequenceAlert: 'Forgetting Check-Out LOCKS next day Check-In · >500m drift opens Location Mismatch',
        narration:
          'Always check out before ending your day — forgetting locks next morning Check-In until closed. Moving >500 meters before Check-Out opens Location Changed to confirm Office or WFH and log why.',
        highlights: ['Prev Shift Lock Guard', '>500m Mismatch Modal'],
        fallbackFrames: 450,
      },
      {
        id: '02d_my_history',
        consequenceAlert: 'My History shows all monthly IST shifts, late half-days & distance flags (Private)',
        narration:
          'Click My History anytime to review all of your monthly check-ins, checkout distances, late half-day flags, and notes.',
        highlights: ['Personal Shift Audit', 'IST Timestamp Logs'],
        fallbackFrames: 240,
      },
    ],
  },
  {
    id: '03_employee_tasks',
    number: '03',
    role: 'EMPLOYEE',
    roleLabel: 'EMPLOYEE · TASKS, CLIENT SYNC & REVIEW',
    title: 'Create Client-Synced Tasks, Blockers & Submit Review',
    subtitle: 'Quick Task Bar linkage, Start, Attach Asset, Blocker Nudge & Assigned Reviewer routing',
    highlights: ['P0 Urgent Shelf', 'Client -> Type/Stage/Qty Sync', 'Assigned Manager Review'],
    consequenceAlert: 'Only the assigned Manager can view & review a task once submitted for review.',
    narration:
      'Add client-linked deliverables in Quick Task Bar, click Start, attach asset links, escalate Blockers, and Submit for Review to your assigned Manager.',
    fallbackFrames: 1050,
    beats: [
      {
        id: '03a_create_sync',
        consequenceAlert: 'Picking a Client auto-syncs Type (Reel/Graphic), Stage & Qty to Client Deliverables',
        narration:
          'Type your deliverable title, toggle P0 Urgent, pick Due Date, and open Client to link Reel or Graphic Type, Workflow Stage, and Quantity before clicking Create Deliverable.',
        highlights: ['P0 Urgent Priority', 'Live Client Sync'],
        fallbackFrames: 420,
      },
      {
        id: '03b_start_asset_blocker',
        consequenceAlert: 'Attach Asset links stay saved for review · Blocked? alerts Managers & enables Nudge',
        narration:
          'Click Start to mark In Progress, click Attach Asset to save Google Drive or Figma links, or click Blocked? to report who is holding work up, nudge teammates, and resolve once clear.',
        highlights: ['Attach Drive / Figma', 'Blocker Nudge & Resolve'],
        fallbackFrames: 420,
      },
      {
        id: '03c_submit_review',
        consequenceAlert: 'STRICT RULE: ONLY the assigned Manager reviewer can view & review once submitted',
        narration:
          'Click Submit for Review, choose your assigned Manager reviewer, verify your asset link, and hit Send to Review. Only that assigned manager can inspect, approve with Kudos, or request revisions.',
        highlights: ['Assigned Reviewer Only', 'Kudos / Revision Loop'],
        fallbackFrames: 330,
      },
    ],
  },
  {
    id: '04_employee_clients_leaves',
    number: '04',
    role: 'EMPLOYEE',
    roleLabel: 'EMPLOYEE · PIPELINE & LEAVE MATH',
    title: 'Client Deliverables Sync & Leave Working-Day Formula',
    subtitle: 'Pre-Production -> Production -> Published & 2 Medical / 1 Personal / 4 Half-Day rules',
    highlights: ['Working Days = Days - Sundays', '2 Medical • 1 Personal Paid', 'Excess / Auto-Leave = Unpaid'],
    consequenceAlert: 'Working Days exclude Sundays; exceeding 2 Medical, 1 Personal, or 4 Half Days creates Unpaid Deductions.',
    narration:
      'Advance pipeline stages cleanly in Client Deliverables, then monitor Working Days (Days minus Sundays), Medical/Personal balances & Unpaid Deductions in Leave Applications.',
    fallbackFrames: 900,
    beats: [
      {
        id: '04a_client_pipeline',
        consequenceAlert: 'Advancing stage buttons keeps monthly Reels & Graphic Posts retainers synced live',
        narration:
          'Inside Client Deliverables, inspect Reels and Graphic Posts side by side with Pre-Production, Production, and Published columns. Add tasks per stage or click advance buttons live.',
        highlights: ['3-Stage Pipeline Sync', 'Reels & Graphics Quotas'],
        fallbackFrames: 360,
      },
      {
        id: '04b_leave_math',
        consequenceAlert: 'Working Days = Days - Sundays · Auto-Leaves & excess Late Half-Days deduct pay',
        narration:
          'Open Leave Applications to verify Working Days minus Sundays, 2 Medical leaves, 1 Personal leave, and 4 paid late half days. Apply for Leave excludes Sundays automatically.',
        highlights: ['Days - Sundays Math', '2 Med / 1 Pers / 4 Half'],
        fallbackFrames: 480,
      },
    ],
  },
  {
    id: '05_manager_review_assign',
    number: '05',
    role: 'MANAGER',
    roleLabel: 'MANAGER · SIGN-OFF & ISOLATION',
    title: 'Manager Review Queue, Kudos & Admin Task Isolation',
    subtitle: 'Open asset links, approve with Kudos or request revisions, assign team work safely',
    highlights: ['Review & Sign-Off Shelf', 'Kudos or Revision Feedback', 'Zero Admin Task Visibility'],
    consequenceAlert: 'Managers approve assigned team deliverables, while Admin tasks & HR payroll stay hidden.',
    narration:
      'Team Board puts deliverables assigned to you in your Review Queue with aging alerts. Inspect assets, award Kudos badges to approve, or request revisions while Admin strategy tasks remain strictly isolated.',
    fallbackFrames: 575,
  },
  {
    id: '06_admin_settings_gps',
    number: '06',
    role: 'ADMIN',
    roleLabel: 'ADMIN · ROSTER & OFFICE GPS',
    title: 'Settings: Add/Edit/Archive Staff & Lock 500m Office GPS',
    subtitle: 'Full employee lifecycle control and HQ latitude/longitude geofence setup',
    highlights: ['Edit / Archive / Delete Users', '+ Add to Workforce', '500m Office GPS Lock'],
    consequenceAlert: 'Saving Office GPS activates the 500m Office Check-In geofence across every employee shift.',
    narration:
      'Open top-right initials -> Settings & Profile to search, edit, archive, delete, or add employees. Switch to Office GPS to save HQ coordinates and enforce the 500-meter attendance boundary firm-wide.',
    fallbackFrames: 817,
  },
  {
    id: '07_admin_attendance_clients',
    number: '07',
    role: 'ADMIN',
    roleLabel: 'ADMIN · ATTENDANCE AUDIT & RETAINERS',
    title: 'Admin Team Monthly Attendance Report & Client Controls',
    subtitle: 'Audit every late flag, geofence reason & mismatch log; add auto-carrying retainers',
    highlights: ['Team Monthly Attendance', 'Auto-Carry Retainer Months', '1-Click Payroll CSV'],
    consequenceAlert: 'Admin Monthly Attendance Report exposes all late arrivals, geofence reasons & >500m checkout deltas.',
    narration:
      'On Team Board, Admins audit every employee shift, late half-day flag, outside-geofence reason, and checkout mismatch — or export CSV. In Client Deliverables, add retainers and edit monthly quotas anytime.',
    fallbackFrames: 766,
  },
  {
    id: '08_admin_leaves_report',
    number: '08',
    role: 'ADMIN',
    roleLabel: 'ADMIN · LEAVE LEDGER & PAYROLL CSV',
    title: 'Leave Approvals & Month-Wise Employee Deduction Report',
    subtitle: 'Approve/reject requests and export Working Days, Auto-Leaves, Half Days & Unpaid totals',
    highlights: ['Approve / Reject + Note', 'Auto-Marked Absent Dates', 'Payroll CSV Export'],
    consequenceAlert: 'Month-Wise Report computes Working Days - Sundays, Late Half Days >4, Auto-Leaves & Unpaid Deductions.',
    narration:
      'Approve or reject pending leave requests with an optional note, then audit the Month-Wise Report of All Employees — complete with auto-marked missed workdays, paid limits, unpaid deductions, and CSV export.',
    fallbackFrames: 559,
  },
];

export const BUMPER_FRAMES = 75;
export const FALLBACK_INTRO_FRAMES = 330;
export const FALLBACK_OUTRO_FRAMES = 300;

export function getChaptersForTrack(track: RoleTrack): TutorialChapterSpec[] {
  if (track === 'EMPLOYEE') {
    return TUTORIAL_CHAPTERS.filter((c) => c.role === 'EMPLOYEE');
  }
  if (track === 'MANAGER') {
    return TUTORIAL_CHAPTERS.filter((c) => c.id === '01_login_themes' || c.role === 'MANAGER');
  }
  if (track === 'ADMIN') {
    return TUTORIAL_CHAPTERS.filter((c) => c.id === '01_login_themes' || c.role === 'ADMIN');
  }
  return TUTORIAL_CHAPTERS;
}
