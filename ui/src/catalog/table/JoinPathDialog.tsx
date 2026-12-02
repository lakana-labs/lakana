/**
 * How does this join to…: a button on the References tab that opens a dialog, where the person
 * names another table and reads the shortest declared paths from this table to it, step by step.
 *
 * @packageDocumentation
 */
import { type JSX, useMemo, useRef, useState } from "react";
import {
  Button,
  Dialog,
  DialogTrigger,
  Form,
  Heading,
  Modal,
  ModalOverlay,
} from "react-aria-components";
import { useTranslation } from "react-i18next";

import { ApiError } from "../../api";
import { getJoinPaths, type JoinPathsOut, type JoinStepOut } from "../../api/graph";
import { dottedTableSearch } from "../../access/suggest";
import { DialogClose } from "../../shell/DialogClose";
import { NamePicker } from "../../shell/NamePicker";
import { PendingButton } from "../../shell/PendingButton";
import { markedName, VisibleText } from "../../shell/VisibleText";
import { problemText } from "../../sign-in/messages";
import { StatusGlyph } from "../../status/StatusGlyph";
import { useTableData } from "./TableContext";
import { TableName } from "./TableName";
import "./tableStrings";

/** Properties of {@link Columns}. */
interface ColumnsProps {
  /** The columns, in the order they pair up. */
  readonly names: readonly string[];
}

/**
 * The join columns of one side of a step, one after the other.
 *
 * @param props - The columns.
 * @param props.names - The columns.
 * @returns The names, a comma between two.
 */
function Columns({ names }: ColumnsProps): JSX.Element {
  return (
    <>
      {names.map((name, index) => (
        <span key={name}>
          {index > 0 && ", "}
          <VisibleText text={name} breakable name />
        </span>
      ))}
    </>
  );
}

/** Properties of {@link Steps}. */
interface StepsProps {
  /** The environment the links stay in. */
  readonly environment: string;
  /** The path's steps, in order. */
  readonly steps: readonly JoinStepOut[];
  /** The list's name, such as "Path 2". */
  readonly label: string;
}

/**
 * One path as an ordered list: each step's tables, linked, with the columns to join on, and a
 * warning glyph and the words where rows fan out.
 *
 * @param props - The steps and the list's name.
 * @param props.environment - The environment the links stay in.
 * @param props.steps - The steps.
 * @param props.label - The list's name.
 * @returns The list.
 */
function Steps({ environment, steps, label }: StepsProps): JSX.Element {
  const { t } = useTranslation();
  return (
    <ol className="join-steps" aria-label={label}>
      {steps.map((step) => (
        <li key={`${step.reference} ${step.from_table}`}>
          <TableName environment={environment} dotted={step.from_name} exists />
          <span aria-hidden="true"> · </span>
          <Columns names={step.from_columns} /> ={" "}
          <TableName environment={environment} dotted={step.to_name} exists />
          <span aria-hidden="true"> · </span>
          <Columns names={step.to_columns} />
          {step.fans_out && (
            <span className="join-fans-out">
              <StatusGlyph kind="warning" size={12} />{" "}
              {t("table.joinPath.fansOut", {
                from: markedName(step.from_name),
                to: markedName(step.to_name),
              })}
            </span>
          )}
        </li>
      ))}
    </ol>
  );
}

/** Properties of {@link Answer}. */
interface AnswerProps {
  /** The environment the links stay in. */
  readonly environment: string;
  /** The table that was asked for. */
  readonly to: string;
  /** What the server answered. */
  readonly answer: JoinPathsOut;
}

/**
 * The answer: the first path open, the others of the same length folded below it, a line when
 * the server has more, and one sentence of its own when there is no path (the server's English
 * reason is not shown).
 *
 * @param props - The answer and what was asked.
 * @param props.environment - The environment the links stay in.
 * @param props.to - The table that was asked for.
 * @param props.answer - What the server answered.
 * @returns The answer.
 */
function Answer({ environment, to, answer }: AnswerProps): JSX.Element {
  const { t } = useTranslation();
  const [first, ...others] = answer.paths;
  if (first === undefined) {
    return <p>{t("table.joinPath.none", { to: markedName(to) })}</p>;
  }
  return (
    <>
      <h3 className="join-heading">
        {t("table.joinPath.shortest", { count: first.steps.length })}
      </h3>
      <Steps
        environment={environment}
        steps={first.steps}
        label={t("table.joinPath.path", { number: 1 })}
      />
      {others.length > 0 && (
        <details className="join-others">
          <summary>{t("table.joinPath.others", { count: others.length })}</summary>
          {others.map((path, index) => (
            <Steps
              // Two paths never follow the same references in the same order.
              key={path.steps.map((step) => step.reference).join(" ")}
              environment={environment}
              steps={path.steps}
              label={t("table.joinPath.path", { number: index + 2 })}
            />
          ))}
        </details>
      )}
      {answer.more_paths && (
        <p className="second">{t("table.joinPath.more", { count: answer.paths.length })}</p>
      )}
    </>
  );
}

/** What the dialog shows: a refusal beside the field, a failure or the answer under it. */
type Shown =
  | { readonly state: "idle" }
  | { readonly state: "refused"; readonly message: string }
  | { readonly state: "failed"; readonly message: string }
  | { readonly state: "answered"; readonly to: string; readonly answer: JoinPathsOut };

/** The answers that refuse the name typed: no table the person may see (404), or no table (422). */
const REFUSALS = new Set([404, 422]);

/** Properties of {@link JoinPathBody}. */
interface JoinPathBodyProps {
  /** Closes the dialog. */
  readonly close: () => void;
}

/**
 * The dialog's content: the table field with its suggestions, Show the path and the answer.
 * This table's own name is refused beside the field without a request; the server's refusal
 * (404 for a name that is no table the person may see, 422) shows there too. Any other failure
 * (the walk ran past its time, the server could not be reached) is an error under the field, and
 * Show the path asks again.
 *
 * @param props - The close handler.
 * @param props.close - Closes the dialog.
 * @returns The content.
 */
function JoinPathBody({ close }: JoinPathBodyProps): JSX.Element {
  const { t } = useTranslation();
  const { ref, table } = useTableData();
  const { environment } = ref;
  const search = useMemo(() => dottedTableSearch(environment), [environment]);
  const [typed, setTyped] = useState("");
  const [pending, setPending] = useState(false);
  const [shown, setShown] = useState<Shown>({ state: "idle" });
  // Set at once, before the button turns pending, so a second submit sends nothing.
  const asking = useRef(false);
  const show = (): void => {
    if (asking.current) return;
    const to = typed.trim();
    if (to === `${ref.namespace}.${ref.name}`) {
      setShown({ state: "refused", message: t("table.joinPath.same") });
      return;
    }
    asking.current = true;
    setPending(true);
    getJoinPaths(environment, `table:${table.uuid}`, to).then(
      (answer) => {
        asking.current = false;
        setPending(false);
        setShown({ state: "answered", to, answer });
      },
      (error: unknown) => {
        asking.current = false;
        setPending(false);
        const message = problemText(t, error);
        setShown(
          error instanceof ApiError && REFUSALS.has(error.status)
            ? { state: "refused", message }
            : { state: "failed", message },
        );
      },
    );
  };
  return (
    <>
      <div className="dialog-body">
        <Heading slot="title" level={2}>
          {t("table.joinPath.title", { table: markedName(ref.name) })}
        </Heading>
        <Form
          className="join-form"
          onSubmit={(event) => {
            // Show the path is pending while the request runs, and show() sends nothing then.
            event.preventDefault();
            show();
          }}
        >
          <NamePicker
            label={t("table.joinPath.field")}
            help={t("table.joinPath.help")}
            value={typed}
            onChange={(value) => {
              setTyped(value);
              if (shown.state === "refused") setShown({ state: "idle" });
            }}
            search={search}
            noMatch={(text) => t("picker.noTable", { name: text, environment })}
            error={shown.state === "refused" ? shown.message : null}
            isRequired
          />
          <div className="button-row">
            <PendingButton type="submit" className="button button-primary" pending={pending}>
              {t("table.joinPath.show")}
            </PendingButton>
          </div>
        </Form>
        {shown.state === "failed" && (
          <p className="step-error join-failed" role="alert">
            <StatusGlyph kind="failed" /> {t("table.joinPath.failed", { reason: shown.message })}
          </p>
        )}
        {/* Always there, so a screen reader hears each answer as it arrives. */}
        <div className="join-answer" aria-live="polite">
          {shown.state === "answered" && (
            <Answer environment={environment} to={shown.to} answer={shown.answer} />
          )}
        </div>
        <div className="step-actions">
          <Button className="button" onPress={close}>
            {t("table.joinPath.close")}
          </Button>
        </div>
      </div>
      <DialogClose onClose={close} />
    </>
  );
}

/**
 * How does this join to…: the button and its dialog. The dialog asks nothing until a table is
 * named; closing it puts the focus back on the button.
 *
 * @returns The button and its dialog.
 */
export function JoinPathDialog(): JSX.Element {
  const { t } = useTranslation();
  return (
    <DialogTrigger>
      <Button className="button">{t("table.joinPath.open")}</Button>
      <ModalOverlay className="palette-overlay" isDismissable>
        <Modal className="float dialog join-path-dialog">
          <Dialog className="palette-dialog dialog-framed">
            {({ close }) => <JoinPathBody close={close} />}
          </Dialog>
        </Modal>
      </ModalOverlay>
    </DialogTrigger>
  );
}
