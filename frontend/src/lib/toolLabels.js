// Human-readable labels for the agent's activity chips. The backend streams raw
// tool names (`tool_start` events); these are what the user actually reads.
const LABELS = {
  launch_app: 'Opening app',
  open_website: 'Opening website',
  play_youtube: 'Playing on YouTube',
  play_spotify: 'Playing on Spotify',
  web_search: 'Searching the web',
  fetch_page: 'Reading page',
  find_files: 'Finding files',
  read_file: 'Reading file',
  write_file: 'Writing file',
  move_file: 'Moving file',
  delete_file: 'Deleting file',
  set_volume: 'Setting volume',
  media_control: 'Media control',
  clipboard: 'Clipboard',
  notify: 'Notification',
  system_info: 'Checking system',
  power_control: 'Power',
  run_shell: 'Running command',
  browser_open: 'Opening browser',
  browser_click: 'Clicking',
  browser_type: 'Typing',
  browser_read: 'Reading page',
  set_personality: 'Adjusting settings',
  remember: 'Remembering',
  forget: 'Forgetting',
  set_reminder: 'Setting reminder',
  manage_reminders: 'Checking reminders',
  morning_briefing: 'Morning briefing',
  window_control: 'Managing windows',
  press_keys: 'Typing',
  look_at_screen: 'Looking at screen',
  check_email: 'Checking email',
  send_email: 'Writing email',
  calendar: 'Checking calendar',
  voice_id: 'Voice recognition',
};

export function toolLabel(name) {
  if (LABELS[name]) return LABELS[name];
  // Unknown tool (a new one added on the backend): "do_thing" -> "Do thing".
  const words = String(name || 'Working').replace(/_/g, ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}
