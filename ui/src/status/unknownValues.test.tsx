import { render, screen } from "@testing-library/react";
import i18next from "i18next";
import type { JSX } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import type { HealthSummaryOut } from "../api";
import type { RunStatus } from "../api/jobs";
import { HealthWord } from "../catalog/HealthWord";
import { kindWord } from "../catalog/cells";
import { DeliveryState } from "../jobs/delivery";
import { RunCells } from "../jobs/RunCells";
import { RunRow } from "../jobs/RunRow";
import { runStatusKind, taskStatusKind } from "../jobs/status";
import { triggerWord } from "../jobs/trigger";
import "../jobs/jobStrings";
import "../settings/packageIndexPageStrings";
import { aJobRun, aNotification } from "../test/jobs";
import { actionWords, roleName, roleSummary, whereText } from "../access/words";
import { secretUseText } from "../access/secretUse";
import { kindOrder } from "../catalog/table/layout";
import { ColumnProfileView } from "../catalog/profile/ColumnProfileView";
import { allowedBecause } from "../catalog/table/reasons";
import { observedWords, reasonWord } from "../catalog/table/health";
import { wordOr } from "../catalog/table/healthWords";
import { wordFor } from "../i18n/serverWord";
import { pageCells } from "../shell/ResultGrid";
import { result } from "../test/table";
import { InstanceState } from "./instanceStatus";
import { ServerState } from "./ServerState";
import { statusOf } from "./status";
import type { DriftState as DriftStateValue } from "../api/models";
import { DriftReason } from "../models/DriftTab";
import { ProfileState } from "../models/TrainingTab";
import { ComparisonState } from "../models/OutcomeComparison";
import {
  ChangeWord,
  DriftResultState,
  DriftKindWord,
  DriftState,
  FormatWord,
  MeasureWord,
  PointerPill,
  ReferenceWord,
  TestStatus,
} from "../models/words";

/**
 * The text of a word a known value renders: plain, without the glyph of an unknown state.
 *
 * @param word - The word's element.
 * @returns Its text.
 */
function knownWord(word: JSX.Element): string | null {
  const { container, unmount } = render(word);
  expect(container.querySelector(".status-glyph-other")).toBeNull();
  const text = container.textContent;
  unmount();
  return text;
}

/**
 * The text of a word an unknown value renders, which must carry the `other` glyph.
 *
 * @param word - The word's element.
 * @returns Its text.
 */
function otherWord(word: JSX.Element): string | null {
  const { container, unmount } = render(word);
  expect(container.querySelector(".status-label .status-glyph-other")).not.toBeNull();
  const text = container.textContent;
  unmount();
  return text;
}

// A list of values that will grow is open (#964): a newer server may send a status, kind or word
// the interface does not know. It is shown by its code, beside the neutral glyph of a state the
// interface does not know, and never as a translation key or an empty glyph.

describe("values the interface does not know", () => {
  it("shows an unknown run status by its code", () => {
    const run = aJobRun({ status: "awaiting_approval" as RunStatus });
    const { container } = render(
      <MemoryRouter>
        <table>
          <tbody>
            <tr>
              <RunCells run={run} />
            </tr>
          </tbody>
        </table>
      </MemoryRouter>,
    );

    const pill = container.querySelector(".status-label");
    expect(pill).toHaveTextContent("awaiting_approval");
    expect(pill).toHaveClass("pill-neutral");
    expect(pill?.querySelector(".status-glyph-other")).not.toBeNull();
    expect(screen.queryByText(/^status\./)).toBeNull();
  });

  it("shows a profile kind it does not know by its counts and its code", () => {
    const { container } = render(
      <ColumnProfileView
        column={{
          name: "shape",
          kind: "geometry\u202e" as never,
          rows: 1200,
          nulls: 4,
          counts_only: false,
          quantiles: [1, 2, 3],
          mean: 2,
          top: [{ value: "POINT (0 0)", count: 3 }],
          other: 1,
          distinct: 2,
          values_hidden: false,
        }}
        sampled={1000}
      />,
    );

    expect(container).toHaveTextContent("geometryU+202E");
    expect(container).toHaveTextContent("1,200");
    expect(container).toHaveTextContent("4 (0.3 %)");
    expect(screen.queryByRole("table")).toBeNull();
    expect(container).not.toHaveTextContent("POINT");
    expect(screen.queryByText(/columnProfile\./)).toBeNull();
  });

  it("shows an unknown notification state by its code", () => {
    const notification = aNotification({ state: "suppressed" as never, attempts: 0 });
    const { container } = render(<DeliveryState notification={notification} />);

    const pill = container.querySelector(".status-label");
    expect(pill).toHaveTextContent("suppressed");
    expect(pill).toHaveClass("pill-neutral");
    expect(pill?.querySelector(".status-glyph-other")).not.toBeNull();
    expect(screen.queryByText(/jobs\.notify/)).toBeNull();
  });

  it("shows an unknown run trigger by its code", () => {
    const t = i18next.t.bind(i18next);
    const run = aJobRun({ trigger: "table_changed" as never, job: "daily" });
    render(
      <MemoryRouter>
        <table>
          <tbody>
            <RunRow run={run} />
          </tbody>
        </table>
      </MemoryRouter>,
    );

    expect(screen.getByText("table_changed")).toBeInTheDocument();
    expect(screen.queryByText(/jobs\.trigger/)).toBeNull();
    expect(triggerWord(t, "schedule")).toBe("Schedule");
    expect(triggerWord(t, "table\u202echanged")).toBe("tableU+202Echanged");
  });

  it("draws an unknown task status as other, and the known ones as before", () => {
    expect(taskStatusKind("awaiting_approval")).toBe("other");
    expect(taskStatusKind("pending")).toBe("queued");
    expect(taskStatusKind("upstream_failed")).toBe("upstream-failed");
    expect(runStatusKind("succeeded")).toBe("succeeded");
  });

  it("never interpolates a server value it shows as sent", () => {
    const t = i18next.t.bind(i18next);

    expect(wordFor(t, "jobs.trigger.{{x}}", "{{x}}")).toBe("{{x}}");
    expect(wordFor(t, "jobs.trigger.$t(status.failed)", "$t(status.failed)")).toBe(
      "$t(status.failed)",
    );
    expect(wordFor(t, "jobs.trigger.deploy", "deploy")).toBe("After a deploy");
  });

  it("shows an unknown state of a list with its own words as other, by its code", () => {
    const { container } = render(
      <ServerState
        glyphs={{ set: "succeeded" }}
        prefix="settings.packageIndexes.credentials.states"
        value="rotating"
      />,
    );
    expect(container.querySelector(".status-glyph-other")).not.toBeNull();
    expect(container).toHaveTextContent("rotating");
    render(
      <ServerState
        glyphs={{ set: "succeeded" }}
        prefix="settings.packageIndexes.credentials.states"
        value="set"
      />,
    );
    expect(screen.getByText("Set")).toBeInTheDocument();
  });

  it("shows an unknown instance state by its code with the neutral glyph", () => {
    const { container } = render(<InstanceState state={"maintenance" as never} />);
    expect(container.querySelector(".status-glyph-other")).not.toBeNull();
    expect(container).toHaveTextContent("maintenance");
  });

  it("names a privilege, a role and a securable kind it does not know as sent", () => {
    const t = i18next.t.bind(i18next);

    expect(actionWords(t, "TRAIN_MODEL" as never)).toBe("TRAIN_MODEL");
    expect(roleName(t, "STEWARD" as never)).toBe("STEWARD");
    expect(roleSummary(t, "STEWARD" as never)).toBe("STEWARD");
    expect(
      whereText(t, {
        kind: "CONNECTION" as never,
        environment: "prod",
        namespace: null,
        table: null,
      }),
    ).toBe("CONNECTION prod");
    expect(
      allowedBecause(
        {
          action: "READ_TABLE",
          allowed: true,
          reason: null,
          via: [
            {
              kind: "role",
              role: "STEWARD",
              group: null,
              scope: { kind: "CONNECTION", environment: "prod", namespace: null, table: null },
            },
          ],
        } as never,
        t,
      ),
    ).toContain("STEWARD");
  });

  it("names a secret's use it does not know as sent", () => {
    const t = i18next.t.bind(i18next);

    expect(
      secretUseText(t, { use: "model" as never, use_target: "churn", environment: "prod" }),
    ).toBe("model churn");
    expect(secretUseText(t, { use: "model" as never, use_target: null, environment: "prod" })).toBe(
      "model",
    );
  });

  it("sorts a lineage kind it does not know after the known ones", () => {
    expect(kindOrder("table")).toBe(0);
    expect(kindOrder("model")).toBe(3);
    expect(kindOrder("constructor")).toBe(3);
  });

  it("takes no state from the object prototype", () => {
    expect(statusOf({ ok: "succeeded" }, "constructor")).toBe("other");
    expect(statusOf({ ok: "succeeded" }, "ok")).toBe("succeeded");
  });

  it("shows an unknown table kind by its code", () => {
    const t = i18next.t.bind(i18next);

    expect(kindWord(t, "MATERIALIZED", null)).toBe("MATERIALIZED");
    expect(kindWord(t, "MATERIALIZED‮", null)).toBe("MATERIALIZEDU+202E");
    expect(kindWord(t, "VIEW", null)).toBe("View");
  });

  it("shows an unknown health word with a neutral glyph", () => {
    const summary = {
      state: "degraded",
      item: "",
      text: "Degraded",
      others: 0,
    } as unknown as HealthSummaryOut;
    const { container } = render(<HealthWord summary={summary} />);

    expect(screen.getByText("Degraded")).toBeInTheDocument();
    expect(container.querySelector(".status-glyph-other")).not.toBeNull();
    expect(container.querySelector(".status-glyph-other circle")).not.toBeNull();
  });

  it("keeps an unknown signal as the server's value", () => {
    const t = i18next.t.bind(i18next);
    const { container } = render(
      <>{wordOr(t, "table.healthTab.signals.names.skew\u202e", "skew\u202e")}</>,
    );

    expect(container).toHaveTextContent("skewU+202E");
    expect(wordOr(t, "table.healthTab.signals.names.drift", "drift")).toBe("Drift");
  });

  it("words the drift reasons it knows and shows one it does not as sent", () => {
    const t = i18next.t.bind(i18next);
    const said = (reason: string): string => observedWords("drift", { reason }, t, "en");

    expect(said("not_finite")).toBe("Values too large to judge");
    expect(said("retyped")).toBe("The column changed type");
    expect(said("too_few_rows")).toBe("Too few rows to judge");
    expect(said("reference_gone")).toBe("The reference snapshot is gone");
    expect(said("too_many_segments")).toBe("reason too_many_segments");
    expect(reasonWord("constructor", t)).toBeNull();
  });

  it("shows an outcome or comparison state it does not know as the table holds it", () => {
    // An outcome set's `<name>_state` and compare_groups' `state` are data in a table: a query
    // shows a value a newer release writes as it is stored, never as a word or a key.
    const page = result({
      columns: [
        { name: "outcome_state", type: "string" },
        { name: "state", type: "string" },
      ],
      masked_columns: [],
      rows: [["withdrawn", "underpowered"]],
      row_count: 1,
    });

    expect(pageCells(page, i18next.t).map((row) => row.map((cell) => cell.text))).toEqual([
      ["withdrawn", "underpowered"],
    ]);
  });

  it("shows an A/B test status or change it does not know as sent", () => {
    const { container } = render(
      <>
        <TestStatus status="paused" />
        <ChangeWord change="split_changed" of="test" />
        <ChangeWord change="parked" of="pointer" />
        <TestStatus status="running" />
        <ChangeWord change="share_changed" of="test" />
      </>,
    );

    const pills = [...container.querySelectorAll(".status-label:has(.status-glyph-other)")];
    expect(pills.map((pill) => pill.textContent)).toEqual(["paused", "split_changed", "parked"]);
    for (const pill of pills) {
      expect(pill).toHaveClass("pill-neutral");
    }
    // A state it knows has its own glyph: Running, the running one.
    const running = screen.getByText("Running").closest(".status-label");
    expect(running?.querySelector(".status-glyph-running")).not.toBeNull();
    expect(screen.getByText("Share changed")).toBeInTheDocument();
    expect(screen.queryByText(/models\./)).toBeNull();
  });

  it("names a model format and a pointer it does not know as sent", () => {
    const { container } = render(<PointerPill pointer="shadow" />);

    expect(container.querySelector(".status-glyph-other")).not.toBeNull();
    expect(container).toHaveTextContent("shadow");
    expect(otherWord(<FormatWord format="onnx" />)).toBe("onnx");
    expect(otherWord(<FormatWord format={"on\u202enx"} />)).toBe("onU+202Enx");
    expect(knownWord(<FormatWord format="xgboost" />)).toBe("XGBoost");
  });

  it("shows a model drift state it does not know as sent", () => {
    const summary = { fired: 0, checked_at: "2026-12-11T05:00:00Z", run_id: null, version: 3 };
    const { container } = render(
      <DriftState summary={{ ...summary, state: "drifting" as DriftStateValue }} />,
    );

    const pill = container.querySelector(".status-label");
    expect(pill).toHaveTextContent("drifting");
    expect(pill).toHaveClass("pill-neutral");
    expect(pill?.querySelector(".status-glyph-other")).not.toBeNull();
    expect(screen.queryByText(/models\./)).toBeNull();
  });

  it("shows a model drift state, kind, measure or reason it does not know as sent", () => {
    const { container } = render(
      <>
        <DriftResultState state="drifting" />
        <DriftResultState state="no_metrics" />
      </>,
    );

    const pill = container.querySelector(".status-label");
    expect(pill).toHaveTextContent("drifting");
    expect(pill?.querySelector(".status-glyph-other")).not.toBeNull();
    expect(screen.getByText("Not judged: no figures recorded")).toBeInTheDocument();
    expect(otherWord(<DriftKindWord kind="label" />)).toBe("label");
    expect(knownWord(<DriftKindWord kind="prediction" />)).toBe("Prediction");
    expect(otherWord(<MeasureWord measure="wasserstein" />)).toBe("wasserstein");
    expect(knownWord(<MeasureWord measure="psi" />)).toBe("PSI");
    expect(otherWord(<ReferenceWord reference="baseline" />)).toBe("baseline");
    expect(knownWord(<ReferenceWord reference="training" />)).toBe("against the training data");
    expect(knownWord(<DriftReason reason="too_many_segments" />)).toBe(
      "Too many segments to profile",
    );
    expect(knownWord(<DriftReason reason="retyped" />)).toBe("The column changed type");
    expect(otherWord(<DriftReason reason="sampled_out" />)).toBe("sampled_out");
    expect(otherWord(<DriftReason reason={"sa\u202empled"} />)).toBe("saU+202Empled");
    expect(screen.queryByText(/models\./)).toBeNull();
  });

  it("shows a training profile state it does not know as sent", () => {
    const { container } = render(<ProfileState state="stale" />);

    const pill = container.querySelector(".status-label");
    expect(pill).toHaveTextContent("stale");
    expect(pill?.querySelector(".status-glyph-other")).not.toBeNull();
  });

  it("words the comparison states it knows and shows one it does not as sent", () => {
    // The Compare page words compare_groups' `state` it knows; the Queries grid above keeps
    // showing every value as stored.
    expect(knownWord(<ComparisonState state="ok" />)).toBe("Enough rows");
    expect(knownWord(<ComparisonState state="too_few" />)).toBe("Too few rows to compare");
    expect(otherWord(<ComparisonState state="underpowered" />)).toBe("underpowered");
    // A state it knows is a pill with its own glyph too, so one column shows one form.
    for (const [state, glyph] of [
      ["ok", "succeeded"],
      ["too_few", "warning"],
    ] as const) {
      const { container, unmount } = render(<ComparisonState state={state} />);
      expect(container.querySelector(`.status-label .status-glyph-${glyph}`)).not.toBeNull();
      unmount();
    }
  });
});
