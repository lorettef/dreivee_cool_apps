let profile: string | undefined;
const preferenceProfileKey = "drivee.preference-profile";

export function withPreferenceProfile(url: string) {
  if (!profile) {
    profile = crypto.randomUUID();
    try {
      const saved = localStorage.getItem(preferenceProfileKey);
      if (saved && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(saved)) {
        profile = saved;
      } else {
        localStorage.setItem(preferenceProfileKey, profile);
      }
    } catch { /* The current page can use its in-memory profile. */ }
  }
  const endpoint = new URL(url, window.location.origin);
  endpoint.searchParams.set("preference_profile", profile);
  return endpoint.toString();
}
