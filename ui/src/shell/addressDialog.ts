/**
 * A dialog the address names (`?usedBy=<column>`, `?check=<name>`, `?asset=<table>`): the link
 * that opens it, and the one way it closes, whether that link or a shared address opened it. A
 * table's Columns and Health tabs and a project version's page use it.
 *
 * @packageDocumentation
 */
import { useCallback, useEffect, useRef } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router";

/** The location state an opening link leaves: the key of the dialog it opened. */
interface OpenedState {
  /** The dialog's key; closing that dialog goes back to the entry before it. */
  readonly dialogOpened?: unknown;
}

/**
 * The address's query with a dialog open, or with none.
 *
 * @param search - The address's query, such as `?up=2`.
 * @param key - The dialog's key, such as `usedBy`.
 * @param value - What the dialog shows, or null for no dialog.
 * @returns The query, with the other keys kept.
 */
export function dialogSearch(search: string, key: string, value: string | null): string {
  const params = new URLSearchParams(search);
  if (value === null) {
    params.delete(key);
  } else {
    params.set(key, value);
  }
  const query = params.toString();
  return query === "" ? "" : `?${query}`;
}

/** The properties of a link that opens a dialog of the address. */
export interface DialogLinkProps {
  /** The same address with the dialog open. */
  readonly to: { readonly search: string };
  /** Marks the entry, so that closing the dialog goes back. */
  readonly state: OpenedState;
  /** Names the link, so that the focus returns to it after a shared address's dialog closes. */
  readonly "data-opens": string;
}

/**
 * What a link spreads to open a dialog of the address.
 *
 * @param key - The dialog's key.
 * @param value - What the dialog shows.
 * @returns The link's properties.
 */
export function useDialogLink(key: string, value: string): DialogLinkProps {
  const { search } = useLocation();
  return {
    to: { search: dialogSearch(search, key, value) },
    state: { dialogOpened: key },
    "data-opens": `${key}=${value}`,
  };
}

/** What {@link useAddressDialog} hands back. */
export interface AddressDialog {
  /** What the address asks the dialog to show; null for no dialog. */
  readonly asked: string | null;
  /** Closes the dialog; a second call before it has closed does nothing. */
  readonly close: () => void;
}

/**
 * The dialog the address names under `key`. Closing it goes back when a link opened it, so Back
 * and × end in the same place, and the dialog puts the focus back on that link; a dialog a shared
 * address opened closes by dropping the key, and the focus goes to the link that would have
 * opened it. Only the first close counts until the address changes: two in a row (× twice, or
 * Close then Escape) never go back twice, which could leave the interface.
 *
 * @param key - The dialog's key, such as `usedBy`.
 * @returns The value asked for and the close.
 */
export function useAddressDialog(key: string): AddressDialog {
  const [params] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const asked = params.get(key);
  const closing = useRef(false);
  // The link to focus once a shared address's dialog has gone.
  const focusAfter = useRef<string | null>(null);
  useEffect(() => {
    // A new address is a new dialog, or none: the next close counts.
    closing.current = false;
  }, [location.key]);
  useEffect(() => {
    const target = focusAfter.current;
    if (asked === null && target !== null) {
      focusAfter.current = null;
      document.querySelector<HTMLElement>(`[data-opens="${CSS.escape(target)}"]`)?.focus();
    }
  }, [asked]);
  const { search } = location;
  const opened = (location.state as OpenedState | null)?.dialogOpened === key;
  const close = useCallback((): void => {
    if (closing.current || asked === null) {
      return;
    }
    closing.current = true;
    if (opened) {
      void navigate(-1);
    } else {
      focusAfter.current = `${key}=${asked}`;
      void navigate({ search: dialogSearch(search, key, null) }, { replace: true });
    }
  }, [asked, key, navigate, opened, search]);
  return { asked, close };
}
