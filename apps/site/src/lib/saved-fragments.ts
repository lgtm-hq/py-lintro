interface SavedFragmentOptions {
  destinations: Record<string, string>;
  fallback?: string;
}

/** Forward known bookmarks, leaving unknown or malformed fragments on the hub. */
export function enableSavedFragments({ destinations, fallback }: SavedFragmentOptions): void {
  const forward = (): void => {
    let fragment: string;
    try {
      fragment = decodeURIComponent(location.hash.slice(1));
    } catch {
      return;
    }
    const destination = Object.hasOwn(destinations, fragment)
      ? destinations[fragment]
      : !fragment
        ? fallback
        : undefined;
    if (!destination) return;
    const target = new URL(
      `${import.meta.env.BASE_URL}${destination.replace(/^\//, '')}`,
      location.origin
    );
    target.search = location.search;
    location.replace(target.href);
  };
  forward();
  window.addEventListener('hashchange', forward);
}
