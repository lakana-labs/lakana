/**
 * The cells a signal's row shows on the Health tab, in the Signals list and in the Signal
 * history alike: what the signal is and what it watches, what it observed against its usual
 * band, and its state as glyph and word.
 *
 * @packageDocumentation
 */
import type { JSX } from "react";
import { useTranslation } from "react-i18next";

import type { HealthSignalOut } from "../../api/table";
import { VisibleText } from "../../shell/VisibleText";
import { StatusGlyph } from "../../status/StatusGlyph";
import { bandWords, observedWords } from "./health";
import { SIGNAL_NAMES, SIGNAL_STATES, wordOr } from "./healthWords";

/** Properties of the signal's cells. */
interface SignalProps {
  /** The signal, as its current state or as one observation of its history. */
  readonly signal: HealthSignalOut;
}

/**
 * Two cells: the signal's name, and the column it watches or the whole table.
 *
 * @param props - The signal.
 * @param props.signal - The signal.
 * @returns The cells.
 */
export function SignalWhatCells({ signal }: SignalProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <>
      <td className="one-line">
        {wordOr(SIGNAL_NAMES, signal.signal, (name) => t(`table.healthTab.signals.names.${name}`))}
      </td>
      <td>
        {signal.column === null ? (
          t("table.healthTab.signals.wholeTable")
        ) : (
          <VisibleText text={signal.column} breakable name />
        )}
      </td>
    </>
  );
}

/**
 * Two cells: what the signal observed, and its usual band. Values a mask or a filter hides stay
 * hidden.
 *
 * @param props - The signal.
 * @param props.signal - The signal.
 * @returns The cells.
 */
export function SignalValueCells({ signal }: SignalProps): JSX.Element {
  const { t, i18n } = useTranslation();
  const hidden = t("table.healthTab.signals.hidden");
  return (
    <>
      <td>
        {signal.values_hidden ? (
          hidden
        ) : signal.observed === null ? (
          t("table.healthTab.signals.nothing")
        ) : (
          <VisibleText text={observedWords(signal.signal, signal.observed, t, i18n.language)} />
        )}
      </td>
      <td>
        {signal.values_hidden ? (
          hidden
        ) : signal.band === null ? (
          t("table.healthTab.signals.noBand")
        ) : (
          <VisibleText
            text={bandWords(signal.signal, signal.band, signal.observed, t, i18n.language)}
          />
        )}
      </td>
    </>
  );
}

/**
 * The signal's state as glyph and word: a fired one warns, or fails where it blocks
 * publication; one within its band succeeds.
 *
 * @param props - The signal.
 * @param props.signal - The signal.
 * @returns The state.
 */
export function SignalState({ signal }: SignalProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <span className="glyph-word">
      {signal.state === "fired" && (
        <StatusGlyph kind={signal.effect === "block" ? "failed" : "warning"} />
      )}
      {signal.state === "ok" && <StatusGlyph kind="succeeded" />}
      {wordOr(SIGNAL_STATES, signal.state, (state) => t(`table.healthTab.signals.states.${state}`))}
    </span>
  );
}
