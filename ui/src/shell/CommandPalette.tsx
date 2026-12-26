/**
 * The command palette (Ctrl/⌘ K): go to any area, take the tour again or see the keyboard
 * shortcuts, by typing a few letters of the command.
 *
 * @packageDocumentation
 */
import { type JSX, useEffect, useRef, useState } from "react";
import {
  Autocomplete,
  Dialog,
  Input,
  Header,
  Menu,
  MenuItem,
  MenuSection,
  Modal,
  ModalOverlay,
  SearchField,
  useFilter,
} from "react-aria-components";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router";

import type { SearchHitOut, SearchKind } from "../api/search";
import { searchPath } from "../search/searchPath";
import { useTour } from "../tour/TourProvider";
import { AREA_NAVIGATION, type ShippedArea } from "./areas";
import { usePaletteSearch } from "./usePaletteSearch";
import { markedName, markedText } from "./VisibleText";
import { wordFor } from "../i18n/serverWord";

/** How long a search may take before the palette says it is searching. */
const SLOW_MS = 1000;

/** Properties of {@link CommandPalette}. */
export interface CommandPaletteProps {
  /** The areas the user sees: one Go-to command each. */
  readonly areas: readonly ShippedArea[];
  /** Whether the palette is open. */
  readonly isOpen: boolean;
  /** Called to open or close it. */
  readonly onOpenChange: (isOpen: boolean) => void;
  /** Opens the keyboard shortcuts. */
  readonly onShortcuts: () => void;
}

/** One command of the palette. */
interface Command {
  /** Its id in the menu. */
  readonly id: string;
  /** What it says. */
  readonly label: string;
  /** What it does, after the palette closed. */
  readonly run: () => void;
}

/** A match of the palette that opens a page. */
interface Match {
  /** Its id in the menu. */
  readonly id: string;
  /** The hit. */
  readonly hit: SearchHitOut;
  /** Where it leads. */
  readonly path: string;
}

/** The matches of one kind that open a page. */
interface MatchGroup {
  /** The kind. */
  readonly kind: SearchKind;
  /** Its matches. */
  readonly matches: readonly Match[];
}

/** Properties of {@link PaletteContent}. */
interface PaletteContentProps {
  /** The areas the user sees. */
  readonly areas: readonly ShippedArea[];
  /** Closes the palette. */
  readonly onClose: () => void;
  /** Opens the keyboard shortcuts. */
  readonly onShortcuts: () => void;
}

/**
 * The palette's content, mounted only while it is open, so every opening starts empty.
 *
 * @param props - The areas and the callbacks.
 * @param props.areas - The areas the user sees.
 * @param props.onClose - Closes the palette.
 * @param props.onShortcuts - Opens the keyboard shortcuts.
 * @returns The search field and the commands.
 */
function PaletteContent({ areas, onClose, onShortcuts }: PaletteContentProps): JSX.Element {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const tour = useTour();
  const { contains } = useFilter({ sensitivity: "base" });
  const [query, setQuery] = useState("");
  const commands: readonly Command[] = [
    ...areas.map((area) => ({
      id: area.id,
      label: t("palette.goTo", { area: t(`areas.${area.id}.name`) }),
      run: () => {
        void navigate(area.path, AREA_NAVIGATION);
      },
    })),
    {
      id: "tour",
      label: t("help.tour"),
      run: () => {
        tour.start();
      },
    },
    { id: "shortcuts", label: t("help.shortcuts"), run: onShortcuts },
  ];
  const search = usePaletteSearch(query);
  // With the matches, the list is taller than its place and scrolls: a scrolling region must be
  // reachable by keyboard (WCAG 2.1.1; axe's scrollable-region-focusable). React Aria's menu
  // takes no tabIndex of its own, so the list is made a tab stop here; the field keeps the
  // virtual focus.
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // Mounted with the dialog, so the ref is set when the effect runs.
    (list.current as HTMLDivElement).setAttribute("tabindex", "0");
  }, []);
  const [now] = useState(() => Date.now());
  const [slow, setSlow] = useState(false);
  const waiting = search.state === "waiting";
  useEffect(() => {
    if (!waiting) {
      return undefined;
    }
    const timer = setTimeout(() => {
      setSlow(true);
    }, SLOW_MS);
    return () => {
      clearTimeout(timer);
      setSlow(false);
    };
  }, [waiting]);
  const found = search.state === "found" ? search : null;
  const hits = found !== null && found.matches.groups.length > 0 ? found : null;
  const groups: readonly MatchGroup[] =
    hits === null
      ? []
      : hits.matches.groups.map((group) => ({
          kind: group.kind,
          matches: group.results.flatMap((hit, n) => {
            const path = hits.module.hitPath(hits.matches.environment, hit);
            return path === null ? [] : [{ id: `hit:${group.kind}:${String(n)}`, hit, path }];
          }),
        }));
  const commandCount = commands.filter((command) => contains(command.label, query)).length;
  const environment = markedName(found?.matches.environment ?? "");
  const marked = markedText(query.trim());
  let status = "";
  if (hits !== null) {
    status = t(hits.matches.capped ? "palette.foundMore" : "palette.found", {
      count: hits.matches.total,
      environment,
    });
    if (commandCount > 0) {
      status = `${status} ${t("palette.results", { count: commandCount })}`;
    }
  } else if (commandCount === 0) {
    status =
      found === null ? t("palette.empty", { query }) : t("palette.emptyIn", { query, environment });
  } else if (query !== "") {
    status = t("palette.results", { count: commandCount });
  }
  let note: string | null = null;
  if (search.state === "failed") {
    note = search.refusal ?? t("palette.searchFailed");
    // The note is not a live region: a failure is announced with the status line.
    status = `${note} ${status}`.trim();
  } else if (waiting && slow) {
    note = t("palette.searching", { environment: markedName(search.environment) });
  }

  const commandItems = commands.map(({ id, label, run }) => (
    <MenuItem
      className="menu-item"
      key={id}
      id={id}
      onAction={() => {
        onClose();
        run();
      }}
    >
      {label}
    </MenuItem>
  ));

  return (
    <Autocomplete
      filter={(text, input, node) =>
        String(node.key).startsWith("hit:") || node.key === "see-all" || contains(text, input)
      }
      inputValue={query}
      onInputChange={setQuery}
    >
      {/* The dialog's one field takes focus as it opens (the WAI-ARIA dialog pattern). */}
      {/* eslint-disable-next-line jsx-a11y/no-autofocus -- see above */}
      <SearchField className="palette-field" aria-label={t("shell.search")} autoFocus>
        <Input className="palette-input" placeholder={t("palette.placeholder")} />
      </SearchField>
      {note !== null && <p className="palette-note">{note}</p>}
      <Menu
        ref={list}
        className="menu palette-menu"
        aria-label={t("palette.commands")}
        renderEmptyState={() => (
          <p className="palette-empty">
            {found === null
              ? t("palette.empty", { query })
              : t("palette.emptyIn", { query, environment })}
          </p>
        )}
      >
        {hits !== null &&
          groups.map(
            (group) =>
              group.matches.length > 0 && (
                <MenuSection className="menu-section" key={group.kind}>
                  <Header className="menu-header">
                    {wordFor(t, `search.kinds.${group.kind}`, group.kind)}
                  </Header>
                  {group.matches.map(({ id, hit, path }) => (
                    <MenuItem
                      className="menu-item"
                      key={id}
                      id={id}
                      textValue={hit.name}
                      onAction={() => {
                        onClose();
                        void navigate(path);
                      }}
                    >
                      <hits.module.HitText
                        environment={hits.matches.environment}
                        hit={hit}
                        now={now}
                        compact
                      />
                    </MenuItem>
                  ))}
                </MenuSection>
              ),
          )}
        {hits !== null && (
          <MenuItem
            className="menu-item"
            id="see-all"
            textValue={marked}
            onAction={() => {
              onClose();
              void navigate(searchPath(hits.matches.q, hits.matches.environment));
            }}
          >
            {t(hits.matches.capped ? "palette.seeAllMore" : "palette.seeAll", {
              count: hits.matches.total,
              query: marked,
            })}
          </MenuItem>
        )}
        {hits !== null ? (
          <MenuSection className="menu-section">
            <Header className="menu-header">{t("palette.commands")}</Header>
            {commandItems}
          </MenuSection>
        ) : (
          commandItems
        )}
      </Menu>
      {/* Mounted with the dialog, so screen readers announce every change (WCAG 4.1.3). */}
      <p className="visually-hidden" role="status">
        {status}
      </p>
    </Autocomplete>
  );
}

/**
 * Renders the palette as a modal dialog. Escape or a click outside closes it and returns focus
 * to where it was; choosing a command closes it and does it.
 *
 * @param props - The areas, the open state and the shortcuts action.
 * @param props.areas - The areas the user sees.
 * @param props.isOpen - Whether the palette is open.
 * @param props.onOpenChange - Called to open or close it.
 * @param props.onShortcuts - Opens the keyboard shortcuts.
 * @returns The palette.
 */
export function CommandPalette({
  areas,
  isOpen,
  onOpenChange,
  onShortcuts,
}: CommandPaletteProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <ModalOverlay
      className="palette-overlay"
      isOpen={isOpen}
      onOpenChange={onOpenChange}
      isDismissable
    >
      <Modal className="palette float">
        <Dialog className="palette-dialog" aria-label={t("shell.search")}>
          <PaletteContent
            areas={areas}
            onClose={() => {
              onOpenChange(false);
            }}
            onShortcuts={onShortcuts}
          />
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
