/**
 * The lint rule `lakana/open-values`: a value the server sent reaches a translation key or a map of
 * words only behind a check that the interface knows it (docs/agent/conventions.md, "Values").
 *
 * @remarks
 * Every set of values in an answer is open (docs/site/reference/stability.md, "Open lists"), so a
 * newer server may send one this interface has no word for. The rule reads three lookups: the key
 * given to `t()` (or `i18nKey`), a constant object indexed by an expression, and a computed name in
 * a destructuring of one. It follows the key to where its value comes from, through variables,
 * properties, parameters and lists, with the type checker. A lookup passes when
 *
 * - every value in the key is the interface's own: a constant of the code, or of a closed union
 *   declared in `src/` outside `src/api/`, whose types describe what the server sends; or
 * - it stands where a check has succeeded: `Object.hasOwn(MAP, key)`, `KNOWN.includes(key)` or
 *   `KNOWN.has(key)` of the interface's own list, `key === "known"`, a type predicate for a union of
 *   the interface's own, or `i18next.exists(key)`.
 *
 * It also reports a value of `src/api/` given to a parameter, a prop, a variable or a state whose type is
 * such a union of the interface's own: past that point it would pass for a value of the interface.
 * A deliberate exception is `// eslint-disable-next-line lakana/open-values -- why`.
 * @packageDocumentation
 */
import type { Rule } from "eslint";
import type { Node } from "estree";
import ts from "typescript";

/** What the lint says about a lookup without a check. */
export const LOOKUP_MESSAGE =
  "A value the server may add to reaches a translation key or a map without a check: use statusOf, wordFor or Object.hasOwn (docs/agent/conventions.md, Values)";

/** What the lint says about a server value given a closed type of the interface. */
export const NARROWED_MESSAGE =
  "A value the server sends is given a closed type of the interface: keep its type from src/api, or check it first (docs/agent/conventions.md, Values)";

/**
 * The type of a translation key that is passed on (`src/i18n/messageKey.ts`): a text the rule takes
 * for the interface's own, since it checks what is given to it.
 */
const MESSAGE_KEY = "MessageKey";

/** The array methods whose callback's first parameter is one of the array's elements. */
const EACH = new Set([
  "map",
  "flatMap",
  "forEach",
  "filter",
  "find",
  "findIndex",
  "some",
  "every",
  "toSorted",
  "sort",
]);

/** The array methods whose result holds only elements of the array. */
const SAME_ELEMENTS = new Set(["filter", "slice", "toSorted", "sort", "toReversed", "reverse"]);

/** The string methods whose result is one value for each value of the text. */
const SAME_TEXT = new Set(["toLowerCase", "toUpperCase", "replace", "replaceAll", "slice"]);

/** The utility types that hold only values of their first argument. */
const SAME_VALUES = new Set([
  "Exclude",
  "Extract",
  "NonNullable",
  "Readonly",
  "Array",
  "ReadonlyArray",
  "Set",
  "ReadonlySet",
]);

/**
 * An expression without the parentheses, assertions and `!` around it.
 *
 * @param node - The expression.
 * @returns What it wraps.
 */
function bare(node: ts.Expression): ts.Expression {
  let inner = node;
  while (
    ts.isParenthesizedExpression(inner) ||
    ts.isAsExpression(inner) ||
    ts.isSatisfiesExpression(inner) ||
    ts.isNonNullExpression(inner)
  ) {
    inner = inner.expression;
  }
  return inner;
}

/**
 * An expression's text, the same however it is wrapped, for a name or a chain of names.
 *
 * @param node - The expression.
 * @returns The text; undefined for an expression that may differ each time it is read.
 */
function pathOf(node: ts.Expression): string | undefined {
  const inner = bare(node);
  if (ts.isIdentifier(inner) || inner.kind === ts.SyntaxKind.ThisKeyword) {
    return inner.getText();
  }
  if (ts.isPropertyAccessExpression(inner)) {
    const base = pathOf(inner.expression);
    return base === undefined ? undefined : `${base}.${inner.name.text}`;
  }
  if (ts.isTemplateExpression(inner)) {
    const parts = inner.templateSpans.map((span) => {
      const path = pathOf(span.expression);
      return path === undefined ? undefined : `\${${path}}${span.literal.text}`;
    });
    return parts.includes(undefined) ? undefined : `${inner.head.text}${parts.join("")}`;
  }
  return undefined;
}

/**
 * Whether a statement always leaves the block it stands in.
 *
 * @param statement - The statement.
 * @returns Whether nothing after it runs.
 */
function leaves(statement: ts.Statement): boolean {
  if (ts.isBlock(statement)) {
    const last = statement.statements.at(-1);
    return last !== undefined && leaves(last);
  }
  return (
    ts.isReturnStatement(statement) ||
    ts.isThrowStatement(statement) ||
    ts.isContinueStatement(statement) ||
    ts.isBreakStatement(statement)
  );
}

/**
 * Whether a type is a closed set of literals, `null`, `undefined` and booleans left out.
 *
 * @param type - The type.
 * @returns Whether each of its values is written in it.
 */
function isClosed(type: ts.Type): boolean {
  const parts = type.isUnion() ? type.types : [type];
  const nothing =
    ts.TypeFlags.Null | ts.TypeFlags.Undefined | ts.TypeFlags.Void | ts.TypeFlags.BooleanLiteral;
  const values = parts.filter((part) => (part.flags & nothing) === 0);
  const literal = ts.TypeFlags.StringLiteral | ts.TypeFlags.NumberLiteral;
  return values.every((part) => (part.flags & literal) !== 0);
}

/** Where values come from, for one program. */
class Origins {
  private readonly checker: ts.TypeChecker;
  private readonly seen = new Set<ts.Node>();
  private readonly known = new Map<ts.Node, boolean>();

  /**
   * Starts with nothing followed.
   *
   * @param checker - The program's type checker.
   */
  constructor(checker: ts.TypeChecker) {
    this.checker = checker;
  }

  /**
   * Whether a node is written in `src/api/`, whose types describe what the server sends.
   *
   * @param node - The node.
   * @returns Whether it is.
   */
  isApi(node: ts.Node): boolean {
    return node.getSourceFile().fileName.includes("/src/api/");
  }

  /**
   * The symbol an expression or a type name stands for, through imports.
   *
   * @param node - The name.
   * @returns The symbol, when there is one.
   */
  symbolOf(node: ts.Node): ts.Symbol | undefined {
    const parent = node.parent;
    const symbol = ts.isShorthandPropertyAssignment(parent)
      ? this.checker.getShorthandAssignmentValueSymbol(parent)
      : this.checker.getSymbolAtLocation(node);
    return symbol !== undefined && (symbol.flags & ts.SymbolFlags.Alias) !== 0
      ? this.checker.getAliasedSymbol(symbol)
      : symbol;
  }

  /**
   * Answers a question about a node once, and "yes" while the same question is being answered: a
   * value that comes from itself adds nothing.
   *
   * @param node - The node.
   * @param answer - The question.
   * @returns The answer.
   */
  private once(node: ts.Node, answer: () => boolean): boolean {
    const known = this.known.get(node);
    if (known !== undefined) {
      return known;
    }
    if (this.seen.has(node)) {
      return true;
    }
    this.seen.add(node);
    const result = answer();
    this.seen.delete(node);
    if (this.seen.size === 0) {
      this.known.set(node, result);
    }
    return result;
  }

  /**
   * Whether every value an expression can have is the interface's own.
   *
   * @param node - The expression.
   * @returns Whether it is.
   */
  isOwn(node: ts.Expression): boolean {
    const inner = bare(node);
    return this.once(inner, () => this.ownValue(inner) || this.isChecked(inner, undefined));
  }

  /**
   * Whether a key may index a map: a value of the interface's own, or one checked against that map.
   *
   * @param key - The key.
   * @param map - The map.
   * @returns Whether it may.
   */
  mayIndex(key: ts.Expression, map: ts.Expression): boolean {
    return this.ownValue(bare(key)) || this.isChecked(key, map);
  }

  private ownValue(node: ts.Expression): boolean {
    if (ts.isLiteralExpression(node) || ts.isPrefixUnaryExpression(node)) {
      return true;
    }
    if (ts.isTemplateExpression(node)) {
      return node.templateSpans.every((span) => this.isOwn(span.expression));
    }
    if (ts.isConditionalExpression(node)) {
      return this.isOwn(node.whenTrue) && this.isOwn(node.whenFalse);
    }
    if (ts.isBinaryExpression(node)) {
      return this.isOwn(node.left) && this.isOwn(node.right);
    }
    if (ts.isCallExpression(node)) {
      return this.ownCall(node);
    }
    if (ts.isElementAccessExpression(node)) {
      return (
        this.ownWords(node.expression) ||
        this.ownElements(node.expression) ||
        this.ownInferred(node)
      );
    }
    if (ts.isIdentifier(node) || ts.isPropertyAccessExpression(node)) {
      if (node.getText() === "undefined") {
        return true;
      }
      const symbol = this.symbolOf(ts.isIdentifier(node) ? node : node.name);
      const declarations = symbol?.declarations ?? [];
      return (
        (declarations.length > 0 && declarations.every((one) => this.ownDeclaration(one))) ||
        this.ownInferred(node)
      );
    }
    return node.kind === ts.SyntaxKind.NullKeyword;
  }

  private ownCall(call: ts.CallExpression): boolean {
    const callee = bare(call.expression);
    if (ts.isIdentifier(callee) && callee.text === "String") {
      return call.arguments.every((argument) => this.isOwn(argument));
    }
    if (ts.isPropertyAccessExpression(callee)) {
      if (SAME_TEXT.has(callee.name.text) && this.isOwn(callee.expression)) {
        return true;
      }
      if (callee.name.text === "find" && this.ownElements(callee.expression)) {
        return true;
      }
    }
    const declaration = this.checker.getResolvedSignature(call)?.declaration;
    const type = declaration?.type;
    if (declaration === undefined || type === undefined || ts.isJSDocSignature(declaration)) {
      return this.ownInferred(call);
    }
    return this.isOwnTypeNode(type) || this.ownPicked(call, declaration) || this.ownInferred(call);
  }

  /**
   * Whether a generic function answers one of the values it was given, all the interface's own:
   * `readChoice(CHOICES, text)` with `<T>(choices: readonly T[], text: string): T | "all"`.
   *
   * @param call - The call.
   * @param declaration - The function as declared.
   * @returns Whether each value it can answer is the interface's own.
   */
  private ownPicked(call: ts.CallExpression, declaration: ts.SignatureDeclaration): boolean {
    const names = new Set((declaration.typeParameters ?? []).map((one) => one.name.text));
    const isParameter = (node: ts.TypeNode): boolean =>
      ts.isTypeReferenceNode(node) && names.has(node.typeName.getText());
    const returned = declaration.type;
    const parts =
      returned === undefined ? [] : ts.isUnionTypeNode(returned) ? returned.types : [returned];
    if (
      !parts.some(isParameter) ||
      !parts.every((one) => isParameter(one) || ts.isLiteralTypeNode(one))
    ) {
      return false;
    }
    const given = declaration.parameters.flatMap((parameter, index) => {
      const argument = call.arguments[index];
      const type = parameter.type;
      if (argument === undefined || type === undefined) return [];
      if (isParameter(type)) return [this.isOwn(argument)];
      const list = ts.isTypeOperatorNode(type) ? type.type : type;
      return ts.isArrayTypeNode(list) && isParameter(list.elementType)
        ? [this.ownElements(argument)]
        : [];
    });
    return given.length > 0 && given.every(Boolean);
  }

  /**
   * Whether an expression is read from a JSON file of the repository, part of the build.
   *
   * @param node - The expression.
   * @returns Whether it is.
   */
  private isBundled(node: ts.Expression): boolean {
    let root = bare(node);
    while (ts.isPropertyAccessExpression(root)) root = bare(root.expression);
    if (!ts.isIdentifier(root)) return false;
    const symbol = this.symbolOf(root);
    const declaration = symbol?.declarations?.[0];
    if (declaration === undefined) return false;
    if (declaration.getSourceFile().fileName.endsWith(".json")) return true;
    return (
      ts.isVariableDeclaration(declaration) &&
      (declaration.parent.flags & ts.NodeFlags.Const) !== 0 &&
      declaration.initializer !== undefined &&
      this.isBundled(declaration.initializer)
    );
  }

  private ownDeclaration(declaration: ts.Declaration): boolean {
    return this.once(declaration, () => {
      if (ts.isVariableDeclaration(declaration)) {
        const list = declaration.parent;
        const constant = (list.flags & ts.NodeFlags.Const) !== 0;
        if (ts.isVariableDeclarationList(list) && ts.isForOfStatement(list.parent)) {
          return this.ownElements(list.parent.expression);
        }
        if (constant && declaration.initializer && this.isOwn(declaration.initializer)) {
          return true;
        }
        return declaration.type !== undefined && this.ownType(declaration.type);
      }
      if (ts.isPropertySignature(declaration) || ts.isPropertyDeclaration(declaration)) {
        return declaration.type !== undefined && this.ownType(declaration.type);
      }
      if (ts.isPropertyAssignment(declaration)) {
        return this.isOwn(declaration.initializer);
      }
      if (ts.isShorthandPropertyAssignment(declaration)) {
        return this.isOwn(declaration.name);
      }
      if (ts.isParameter(declaration)) {
        return declaration.type === undefined
          ? this.ownCallbackParameter(declaration)
          : this.ownType(declaration.type);
      }
      if (ts.isBindingElement(declaration)) {
        return this.ownBinding(declaration);
      }
      return false;
    });
  }

  /**
   * A property taken out of an object: `{ kind }` of the props.
   *
   * @param binding - The name it is given.
   * @returns Whether it is.
   */
  private ownBinding(binding: ts.BindingElement): boolean {
    const pattern = binding.parent;
    const holder = pattern.parent;
    if (ts.isArrayBindingPattern(pattern)) {
      // [key, value] of Object.entries(MAP), or of a constant list of rows.
      const index = pattern.elements.indexOf(binding);
      if (ts.isVariableDeclaration(holder) && holder.type && ts.isTupleTypeNode(holder.type)) {
        const element = holder.type.elements[index];
        return element !== undefined && this.ownType(element);
      }
      // const [tab, setTab] = useState<Tab>(…): what goes in is checked where it is given.
      const state = ts.isVariableDeclaration(holder) ? holder.initializer : undefined;
      if (index === 0 && state !== undefined && ts.isCallExpression(bare(state))) {
        return this.isOwnTypeNode(this.stateType(bare(state) as ts.CallExpression));
      }
      const list =
        ts.isParameter(holder) && ts.isFunctionLike(holder.parent)
          ? this.listOf(holder)
          : ts.isVariableDeclaration(holder) && ts.isForOfStatement(holder.parent.parent)
            ? holder.parent.parent.expression
            : undefined;
      return (
        list !== undefined &&
        ((index === 0 && this.ownKeys(list, "entries")) || this.ownColumn(list, index))
      );
    }
    const name = binding.propertyName ?? binding.name;
    if (!ts.isIdentifier(name) || binding.dotDotDotToken !== undefined) {
      return false;
    }
    if (binding.initializer !== undefined && !this.isOwn(binding.initializer)) {
      return false;
    }
    const property = this.checker.getTypeAtLocation(pattern).getProperty(name.text);
    const declarations = property?.declarations ?? [];
    return declarations.length > 0 && declarations.every((one) => this.ownDeclaration(one));
  }

  /**
   * Whether one column of a constant list of rows, `[["docs", "help.docs"], …]`, is its own.
   *
   * @param node - The list.
   * @param index - The column's place.
   * @returns Whether it is.
   */
  private ownColumn(node: ts.Expression, index: number): boolean {
    const symbol = ts.isIdentifier(bare(node)) ? this.symbolOf(bare(node)) : undefined;
    const declaration = symbol?.valueDeclaration;
    const rows =
      declaration !== undefined && ts.isVariableDeclaration(declaration) && declaration.initializer
        ? bare(declaration.initializer)
        : undefined;
    return (
      rows !== undefined &&
      ts.isArrayLiteralExpression(rows) &&
      rows.elements.every((row) => {
        const cells = ts.isExpression(row) ? bare(row) : undefined;
        const cell =
          cells !== undefined && ts.isArrayLiteralExpression(cells)
            ? cells.elements[index]
            : undefined;
        return cell !== undefined && this.isOwn(cell);
      })
    );
  }

  /**
   * The list whose elements a callback's first parameter is given.
   *
   * @param parameter - The callback's parameter.
   * @returns The list, when there is one.
   */
  private listOf(parameter: ts.ParameterDeclaration): ts.Expression | undefined {
    const callback = parameter.parent;
    const call = callback.parent;
    if (
      callback.parameters[0] === parameter &&
      ts.isCallExpression(call) &&
      call.arguments[0] === callback &&
      ts.isPropertyAccessExpression(call.expression) &&
      EACH.has(call.expression.name.text)
    ) {
      return call.expression.expression;
    }
    return undefined;
  }

  private ownCallbackParameter(parameter: ts.ParameterDeclaration): boolean {
    const list = this.listOf(parameter);
    return list !== undefined && this.ownElements(list);
  }

  /**
   * Whether a list is `Object.keys` or `Object.entries` of a constant object.
   *
   * @param node - The list.
   * @param method - Which of the two.
   * @returns Whether it is.
   */
  private ownKeys(node: ts.Expression, method: "keys" | "entries"): boolean {
    const call = bare(node);
    const from = ts.isCallExpression(call) ? call.arguments[0] : undefined;
    return (
      ts.isCallExpression(call) &&
      from !== undefined &&
      call.expression.getText() === `Object.${method}` &&
      this.constantObject(from)
    );
  }

  /**
   * Whether every element of a list is the interface's own.
   *
   * @param node - The list.
   * @returns Whether it is.
   */
  ownElements(node: ts.Expression): boolean {
    const list = bare(node);
    if (this.isBundled(list)) {
      return true;
    }
    if (ts.isArrayLiteralExpression(list)) {
      return list.elements.every((element) =>
        ts.isSpreadElement(element) ? this.ownElements(element.expression) : this.isOwn(element),
      );
    }
    if (ts.isConditionalExpression(list)) {
      return this.ownElements(list.whenTrue) && this.ownElements(list.whenFalse);
    }
    if (ts.isNewExpression(list) && list.expression.getText() === "Set") {
      return list.arguments?.[0] !== undefined && this.ownElements(list.arguments[0]);
    }
    if (ts.isCallExpression(list)) {
      if (this.ownKeys(list, "keys")) {
        return true;
      }
      const callee = list.expression;
      if (ts.isPropertyAccessExpression(callee) && SAME_ELEMENTS.has(callee.name.text)) {
        return this.ownElements(callee.expression);
      }
      if (ts.isPropertyAccessExpression(callee) && callee.name.text === "map") {
        const each = list.arguments[0];
        return each !== undefined && ts.isArrowFunction(each) && !ts.isBlock(each.body)
          ? this.isOwn(each.body)
          : false;
      }
      return this.isOwnTypeNode(this.checker.getResolvedSignature(list)?.declaration?.type);
    }
    const symbol =
      ts.isIdentifier(list) || ts.isPropertyAccessExpression(list)
        ? this.symbolOf(ts.isIdentifier(list) ? list : list.name)
        : undefined;
    const declarations = symbol?.declarations ?? [];
    return (
      declarations.length > 0 &&
      declarations.every((one) => {
        const constant =
          (ts.isVariableDeclaration(one) && (one.parent.flags & ts.NodeFlags.Const) !== 0) ||
          ts.isPropertyAssignment(one)
            ? one.initializer
            : undefined;
        return (
          (constant !== undefined && this.once(one, () => this.ownElements(constant))) ||
          this.ownDeclaration(one)
        );
      })
    );
  }

  /**
   * Whether an expression is an object written in the code, with its keys.
   *
   * @param node - The expression.
   * @returns Whether it is a constant object that is not empty.
   */
  constantObject(node: ts.Expression): boolean {
    const inner = bare(node);
    if (ts.isObjectLiteralExpression(inner)) {
      return inner.properties.some(
        (one) => !ts.isSpreadAssignment(one) || this.constantObject(one.expression),
      );
    }
    if (ts.isCallExpression(inner) && inner.expression.getText() === "Object.freeze") {
      return inner.arguments[0] !== undefined && this.constantObject(inner.arguments[0]);
    }
    if (ts.isConditionalExpression(inner)) {
      return this.constantObject(inner.whenTrue) || this.constantObject(inner.whenFalse);
    }
    if (ts.isIdentifier(inner) || ts.isPropertyAccessExpression(inner)) {
      const symbol = this.symbolOf(ts.isIdentifier(inner) ? inner : inner.name);
      return (symbol?.declarations ?? []).some(
        (one) =>
          (ts.isVariableDeclaration(one) || ts.isPropertyAssignment(one)) &&
          one.initializer !== undefined &&
          !this.seen.has(one) &&
          this.constantObject(one.initializer),
      );
    }
    return false;
  }

  /**
   * Whether every value of a constant object is the interface's own, whatever the key.
   *
   * @param node - The object.
   * @returns Whether it is.
   */
  private ownWords(node: ts.Expression): boolean {
    const inner = bare(node);
    if (ts.isObjectLiteralExpression(inner)) {
      return (
        inner.properties.length > 0 &&
        inner.properties.every((one) => ts.isPropertyAssignment(one) && this.isOwn(one.initializer))
      );
    }
    const symbol = ts.isIdentifier(inner) ? this.symbolOf(inner) : undefined;
    const declaration = symbol?.valueDeclaration;
    return (
      declaration !== undefined &&
      ts.isVariableDeclaration(declaration) &&
      (declaration.parent.flags & ts.NodeFlags.Const) !== 0 &&
      declaration.initializer !== undefined &&
      this.ownWords(declaration.initializer)
    );
  }

  /**
   * Whether an expression without a declaration to follow has a named union of the interface.
   *
   * @param node - The expression.
   * @returns Whether it is.
   */
  private ownInferred(node: ts.Expression): boolean {
    const type = this.checker.getNonNullableType(this.checker.getTypeAtLocation(node));
    const declarations = type.aliasSymbol?.declarations ?? [];
    return (
      isClosed(type) &&
      declarations.length > 0 &&
      declarations.every((one) => ts.isTypeAliasDeclaration(one) && this.ownAlias(one))
    );
  }

  private ownAlias(alias: ts.TypeAliasDeclaration): boolean {
    return !this.isApi(alias) && this.ownType(alias.type);
  }

  /**
   * Whether a type (or a list's elements) is a closed union declared by the interface.
   *
   * @param node - The type as written.
   * @returns Whether each of its values is the interface's own.
   */
  ownType(node: ts.TypeNode): boolean {
    return !this.isApi(node) && this.once(node, () => this.ownTypeOf(node));
  }

  /**
   * {@link ownType} for a function's declared answer, which JavaScript declares in a comment.
   *
   * @param node - The answer's type, when it is declared.
   * @returns Whether it is.
   */
  private isOwnTypeNode(node: ts.TypeNode | ts.JSDocReturnTag | undefined): boolean {
    return node !== undefined && !ts.isJSDocReturnTag(node) && this.ownType(node);
  }

  private ownTypeOf(node: ts.TypeNode): boolean {
    if (ts.isLiteralTypeNode(node)) {
      return true;
    }
    if (ts.isParenthesizedTypeNode(node)) {
      return this.ownType(node.type);
    }
    if (ts.isUnionTypeNode(node)) {
      return node.types.every((one) => this.ownType(one));
    }
    if (ts.isArrayTypeNode(node)) {
      return this.ownType(node.elementType);
    }
    if (ts.isTemplateLiteralTypeNode(node)) {
      return node.templateSpans.every((span) => this.ownType(span.type));
    }
    if (ts.isTypeOperatorNode(node)) {
      return node.operator === ts.SyntaxKind.KeyOfKeyword
        ? isClosed(this.checker.getTypeFromTypeNode(node)) && this.ownNames(node.type)
        : this.ownType(node.type);
    }
    if (ts.isIndexedAccessTypeNode(node)) {
      const object = ts.isParenthesizedTypeNode(node.objectType)
        ? node.objectType.type
        : node.objectType;
      if (ts.isTypeQueryNode(object)) {
        return (
          isClosed(this.checker.getTypeFromTypeNode(node)) && this.constantName(object.exprName)
        );
      }
      const index = node.indexType;
      if (ts.isLiteralTypeNode(index) && ts.isStringLiteral(index.literal)) {
        const property = this.checker.getTypeFromTypeNode(object).getProperty(index.literal.text);
        const declarations = property?.declarations ?? [];
        return declarations.length > 0 && declarations.every((one) => this.ownDeclaration(one));
      }
      return false;
    }
    if (ts.isTypeReferenceNode(node)) {
      const symbol = this.symbolOf(node.typeName);
      const alias = symbol?.declarations?.find((one) => ts.isTypeAliasDeclaration(one));
      const argument = node.typeArguments?.[0];
      if (argument !== undefined && SAME_VALUES.has(node.typeName.getText())) {
        return this.ownType(argument);
      }
      return (
        alias !== undefined &&
        node.typeArguments === undefined &&
        (alias.name.text === MESSAGE_KEY || this.ownAlias(alias))
      );
    }
    return (
      node.kind === ts.SyntaxKind.BooleanKeyword || node.kind === ts.SyntaxKind.UndefinedKeyword
    );
  }

  /**
   * Whether the names of an object type are written by the interface: `keyof` of it.
   *
   * @param node - The object type as written.
   * @returns Whether it is.
   */
  private ownNames(node: ts.TypeNode): boolean {
    if (ts.isTypeQueryNode(node)) {
      return this.constantName(node.exprName);
    }
    if (!ts.isTypeReferenceNode(node) || this.isApi(node)) {
      return false;
    }
    if (node.typeName.getText() === "Record" && node.typeArguments?.[0] !== undefined) {
      return this.ownType(node.typeArguments[0]);
    }
    const declaration = this.symbolOf(node.typeName)?.declarations?.[0];
    if (declaration === undefined || this.isApi(declaration)) {
      return false;
    }
    return ts.isTypeAliasDeclaration(declaration)
      ? ts.isTypeLiteralNode(declaration.type) || this.ownNames(declaration.type)
      : ts.isInterfaceDeclaration(declaration);
  }

  /**
   * Whether a name used in `typeof NAME` is a constant whose values are written in the code.
   *
   * @param name - The name.
   * @returns Whether it is.
   */
  private constantName(name: ts.EntityName): boolean {
    const declarations = this.symbolOf(name)?.declarations ?? [];
    return declarations.some(
      (one) => ts.isVariableDeclaration(one) && one.initializer !== undefined,
    );
  }

  /**
   * Whether a lookup stands where a check of its key has succeeded.
   *
   * @param key - The key, where it is used.
   * @param map - The map it is looked up in; undefined for a translation key.
   * @returns Whether an unknown value never reaches it.
   */
  isChecked(key: ts.Expression, map: ts.Expression | undefined): boolean {
    const path = pathOf(key);
    if (path === undefined || this.mayChange(key)) {
      return false;
    }
    let node: ts.Node = key;
    while (!ts.isSourceFile(node.parent)) {
      const parent = node.parent;
      if (ts.isConditionalExpression(parent) && node !== parent.condition) {
        if (this.implies(parent.condition, node === parent.whenTrue, path, map)) {
          return true;
        }
      } else if (ts.isBinaryExpression(parent) && node === parent.right) {
        const operator = parent.operatorToken.kind;
        const and = operator === ts.SyntaxKind.AmpersandAmpersandToken;
        const or = operator === ts.SyntaxKind.BarBarToken;
        if ((and || or) && this.implies(parent.left, and, path, map)) {
          return true;
        }
      } else if (ts.isIfStatement(parent) && node !== parent.expression) {
        if (this.implies(parent.expression, node === parent.thenStatement, path, map)) {
          return true;
        }
      } else if (ts.isBlock(parent)) {
        const before = parent.statements.slice(0, parent.statements.indexOf(node as ts.Statement));
        const left = before.some(
          (one) =>
            ts.isIfStatement(one) &&
            leaves(one.thenStatement) &&
            this.implies(one.expression, false, path, map),
        );
        if (left) {
          return true;
        }
      }
      node = parent;
    }
    return false;
  }

  /**
   * Whether a key is a variable that may be given another value after its check.
   *
   * @param key - The key.
   * @returns Whether it is declared with `let`.
   */
  private mayChange(key: ts.Expression): boolean {
    const inner = bare(key);
    const declaration = ts.isIdentifier(inner) ? this.symbolOf(inner)?.valueDeclaration : undefined;
    return (
      declaration !== undefined &&
      ts.isVariableDeclaration(declaration) &&
      (declaration.parent.flags & ts.NodeFlags.Const) === 0
    );
  }

  /**
   * Whether a condition being true (or false) means that the key is known.
   *
   * @param condition - The condition.
   * @param truth - Whether it is known to be true, or to be false.
   * @param path - The key's text ({@link pathOf}).
   * @param map - The map the key is looked up in; undefined for a translation key.
   * @returns Whether the key is known then.
   */
  private implies(
    condition: ts.Expression,
    truth: boolean,
    path: string,
    map: ts.Expression | undefined,
  ): boolean {
    const test = bare(condition);
    if (ts.isPrefixUnaryExpression(test) && test.operator === ts.SyntaxKind.ExclamationToken) {
      return this.implies(test.operand, !truth, path, map);
    }
    if (ts.isBinaryExpression(test)) {
      const operator = test.operatorToken.kind;
      if (this.isStatusCheck(test, truth, path)) {
        return true;
      }
      const and = operator === ts.SyntaxKind.AmpersandAmpersandToken;
      if (and || operator === ts.SyntaxKind.BarBarToken) {
        const left = this.implies(test.left, truth, path, map);
        const right = this.implies(test.right, truth, path, map);
        return and === truth ? left || right : left && right;
      }
      const same = truth
        ? ts.SyntaxKind.EqualsEqualsEqualsToken
        : ts.SyntaxKind.ExclamationEqualsEqualsToken;
      return (
        operator === same && pathOf(test.left) === path && ts.isStringLiteralLike(bare(test.right))
      );
    }
    if (ts.isIdentifier(test)) {
      const declaration = this.symbolOf(test)?.valueDeclaration;
      return (
        declaration !== undefined &&
        ts.isVariableDeclaration(declaration) &&
        (declaration.parent.flags & ts.NodeFlags.Const) !== 0 &&
        declaration.initializer !== undefined &&
        this.implies(declaration.initializer, truth, path, map)
      );
    }
    return truth && ts.isCallExpression(test) && this.isCheck(test, path, map);
  }

  /**
   * Whether a comparison says that `statusOf(MAP, key)` is not `other`.
   *
   * @param test - The comparison.
   * @param truth - Whether it is known to be true, or to be false.
   * @param path - The key's text.
   * @returns Whether the key is known then.
   */
  private isStatusCheck(test: ts.BinaryExpression, truth: boolean, path: string): boolean {
    const operator = truth
      ? ts.SyntaxKind.ExclamationEqualsEqualsToken
      : ts.SyntaxKind.EqualsEqualsEqualsToken;
    const other = bare(test.right);
    if (test.operatorToken.kind !== operator || !ts.isStringLiteral(other)) {
      return false;
    }
    let state = bare(test.left);
    if (ts.isIdentifier(state)) {
      const declaration = this.symbolOf(state)?.valueDeclaration;
      const constant =
        declaration !== undefined &&
        ts.isVariableDeclaration(declaration) &&
        (declaration.parent.flags & ts.NodeFlags.Const) !== 0;
      state = constant && declaration.initializer ? bare(declaration.initializer) : state;
    }
    return (
      other.text === "other" &&
      ts.isCallExpression(state) &&
      state.expression.getText() === "statusOf" &&
      state.arguments[1] !== undefined &&
      pathOf(state.arguments[1]) === path
    );
  }

  /**
   * Whether a call that answers true means that the key is known.
   *
   * @param call - The call.
   * @param path - The key's text.
   * @param map - The map the key is looked up in; undefined for a translation key.
   * @returns Whether the key is known then.
   */
  private isCheck(call: ts.CallExpression, path: string, map: ts.Expression | undefined): boolean {
    const callee = call.expression;
    const [first, second] = call.arguments;
    if (first === undefined) {
      return false;
    }
    if (callee.getText() === "Object.hasOwn" && second !== undefined) {
      const same = map === undefined ? this.constantObject(first) : pathOf(first) === pathOf(map);
      return same && pathOf(second) === path;
    }
    if (pathOf(first) !== path) {
      return false;
    }
    if (ts.isPropertyAccessExpression(callee)) {
      if (callee.name.text === "includes" || callee.name.text === "has") {
        return this.ownElements(callee.expression);
      }
      if (callee.name.text === "exists") {
        return map === undefined;
      }
    }
    const declaration = this.checker.getResolvedSignature(call)?.declaration;
    const declared = declaration?.type;
    if (declared !== undefined && ts.isTypePredicateNode(declared)) {
      return declared.type !== undefined && this.ownType(declared.type);
    }
    // A function that answers the check itself: `return KNOWN.includes(kind);`.
    const body =
      declaration !== undefined && ts.isFunctionDeclaration(declaration)
        ? declaration.body?.statements
        : undefined;
    const only = body?.length === 1 ? body[0] : undefined;
    const name = declaration?.parameters[0]?.name;
    return (
      map === undefined &&
      only !== undefined &&
      ts.isReturnStatement(only) &&
      only.expression !== undefined &&
      name !== undefined &&
      ts.isIdentifier(name) &&
      this.implies(only.expression, true, name.text, undefined)
    );
  }

  /**
   * Whether a value of a closed type from `src/api/` is given to a type of the interface's own.
   *
   * @param value - The value given.
   * @param declared - The type as written where it goes: a parameter's, a prop's, a variable's.
   * @returns Whether the value would pass for one of the interface's own from there on.
   */
  isNarrowed(value: ts.Expression, declared: ts.TypeNode | undefined): boolean {
    // An assertion is reported by itself.
    if (declared === undefined || ts.isAsExpression(value) || ts.isStringLiteralLike(bare(value))) {
      return false;
    }
    // A union of texts, or a key passed on; never one of booleans or numbers alone.
    const text = ts.TypeFlags.StringLike;
    const type = this.checker.getNonNullableType(this.checker.getTypeFromTypeNode(declared));
    const holdsText = (type.isUnion() ? type.types : [type]).some(
      (one) => (one.flags & text) !== 0,
    );
    return holdsText && this.ownType(declared) && !this.isOwn(value);
  }

  /**
   * The type a call's parameter is declared with.
   *
   * @param call - The call.
   * @param index - The argument's place.
   * @returns The type as written, when there is one.
   */
  parameterType(call: ts.CallExpression, index: number): ts.TypeNode | undefined {
    const parameter = this.checker.getResolvedSignature(call)?.declaration?.parameters[index];
    return parameter !== undefined && ts.isParameter(parameter) ? parameter.type : undefined;
  }

  /**
   * The type a variable or a property is declared with where it is given another value.
   *
   * @param target - What is assigned to.
   * @returns The type as written, when there is one.
   */
  assignedType(target: ts.Expression): ts.TypeNode | undefined {
    const inner = bare(target);
    const name = ts.isPropertyAccessExpression(inner) ? inner.name : inner;
    const declaration = this.symbolOf(name)?.valueDeclaration;
    return declaration !== undefined &&
      (ts.isVariableDeclaration(declaration) ||
        ts.isParameter(declaration) ||
        ts.isPropertySignature(declaration))
      ? declaration.type
      : undefined;
  }

  /**
   * The type a React state is written with, `useState<Tab>(…)`, for a call that gives it a value:
   * that call itself, or one of its setter.
   *
   * @param call - The call.
   * @returns The type as written, when there is one.
   */
  stateType(call: ts.CallExpression): ts.TypeNode | undefined {
    const callee = bare(call.expression);
    const name = ts.isPropertyAccessExpression(callee) ? callee.name.text : callee.getText();
    if (name === "useState") {
      return call.typeArguments?.[0];
    }
    const setter = ts.isIdentifier(callee) ? this.symbolOf(callee)?.valueDeclaration : undefined;
    const state =
      setter !== undefined &&
      ts.isBindingElement(setter) &&
      ts.isArrayBindingPattern(setter.parent) &&
      setter.parent.elements[1] === setter &&
      ts.isVariableDeclaration(setter.parent.parent)
        ? setter.parent.parent.initializer
        : undefined;
    return state !== undefined && ts.isCallExpression(bare(state))
      ? this.stateType(bare(state) as ts.CallExpression)
      : undefined;
  }

  /**
   * The type a prop or a property is declared with.
   *
   * @param name - The name where it is given a value.
   * @returns The type as written, when there is one.
   */
  propertyType(name: ts.Node): ts.TypeNode | undefined {
    const declaration = this.symbolOf(name)?.declarations?.[0];
    return declaration !== undefined && ts.isPropertySignature(declaration)
      ? declaration.type
      : undefined;
  }

  /**
   * The type an object's property is declared with where the object is given.
   *
   * @param property - The property of the object written in the code.
   * @returns The type as written, when there is one.
   */
  contextualType(
    property: ts.PropertyAssignment | ts.ShorthandPropertyAssignment,
  ): ts.TypeNode | undefined {
    const object = this.checker.getContextualType(property.parent);
    const declaration = object?.getProperty(property.name.getText())?.declarations?.[0];
    return declaration !== undefined && ts.isPropertySignature(declaration)
      ? declaration.type
      : undefined;
  }

  /**
   * Whether an expression is indexed by name, rather than by position.
   *
   * @param node - The expression.
   * @returns Whether it is a constant object of the code.
   */
  isMap(node: ts.Expression): boolean {
    if (this.constantObject(node)) {
      return true;
    }
    // A map given to a helper: a parameter or a prop of a type such as Record<string, StatusKind>,
    // whose values are the interface's own words, never a record of data.
    const inner = bare(node);
    const type = this.checker.getNonNullableType(this.checker.getTypeAtLocation(inner));
    const symbol = ts.isIdentifier(inner)
      ? this.symbolOf(inner)
      : ts.isPropertyAccessExpression(inner)
        ? this.symbolOf(inner.name)
        : undefined;
    const declaration = symbol?.valueDeclaration;
    return (
      declaration !== undefined &&
      (ts.isParameter(declaration) ||
        ts.isBindingElement(declaration) ||
        ts.isPropertySignature(declaration)) &&
      !this.isApi(declaration) &&
      this.holdsWords(type)
    );
  }

  /**
   * Whether a type maps texts to a closed union.
   *
   * @param type - The type.
   * @returns Whether it is.
   */
  private holdsWords(type: ts.Type): boolean {
    const value = this.checker.getIndexTypeOfType(type, ts.IndexKind.String);
    const parts = value === undefined ? [] : value.isUnion() ? value.types : [value];
    return value !== undefined && isClosed(value) && parts.some((one) => one.isStringLiteral());
  }

  /**
   * Whether an expression is i18next's translation function, whatever it is called.
   *
   * @param node - The callee.
   * @returns Whether calling it looks up a key.
   */
  isTranslate(node: ts.Expression): boolean {
    const name = ts.isPropertyAccessExpression(node) ? node.name.text : node.getText();
    if (name === "t") {
      return true;
    }
    if (!ts.isIdentifier(node)) {
      return false;
    }
    const type = this.checker.getTypeAtLocation(node);
    return (type.aliasSymbol ?? type.getSymbol())?.name === "TFunction";
  }
}

/** The part of typescript-eslint's parser services the rule reads. */
interface Services {
  /** The program the file belongs to. */
  readonly program: ts.Program;
  /** The TypeScript node of each syntax node. */
  readonly esTreeNodeToTSNodeMap: { get: (node: Node) => ts.Node };
}

const origins = new WeakMap<ts.Program, Origins>();

/** The rule. */
export const openValues: Rule.RuleModule = {
  meta: {
    type: "problem",
    docs: { description: "A server value is looked up only behind a check that it is known." },
    schema: [],
  },
  create(context) {
    const services = context.sourceCode.parserServices as Services;
    const from = origins.get(services.program) ?? new Origins(services.program.getTypeChecker());
    origins.set(services.program, from);
    const typed = (node: Node): ts.Node => services.esTreeNodeToTSNodeMap.get(node);

    const checkKey = (node: Node, key: ts.Expression): void => {
      const inner = bare(key);
      const keys = ts.isArrayLiteralExpression(inner) ? [...inner.elements] : [inner];
      if (!keys.every((one) => from.isOwn(one))) {
        context.report({ node, message: LOOKUP_MESSAGE });
      }
    };

    const checkGiven = (node: Node, value: ts.Expression, declared: ts.TypeNode | undefined) => {
      if (from.isNarrowed(value, declared)) {
        context.report({ node, message: NARROWED_MESSAGE });
      }
    };

    return {
      JSXAttribute(node: Node) {
        const attribute = typed(node) as ts.JsxAttribute;
        const value = attribute.initializer;
        if (value !== undefined && ts.isJsxExpression(value) && value.expression !== undefined) {
          checkGiven(node, value.expression, from.propertyType(attribute.name));
        }
      },
      TSAsExpression(node: Node) {
        const assertion = typed(node);
        if (ts.isAsExpression(assertion)) checkGiven(node, assertion.expression, assertion.type);
      },
      "ObjectExpression > Property"(node: Node) {
        const property = typed(node);
        if (ts.isPropertyAssignment(property)) {
          checkGiven(node, property.initializer, from.contextualType(property));
        } else if (ts.isShorthandPropertyAssignment(property)) {
          checkGiven(node, property.name, from.contextualType(property));
        }
      },
      ReturnStatement(node) {
        const given = typed(node);
        if (ts.isReturnStatement(given) && given.expression !== undefined) {
          checkGiven(node, given.expression, ts.findAncestor(given, ts.isFunctionLike)?.type);
        }
      },
      "ArrowFunctionExpression[expression=true]"(node: Node) {
        const arrow = typed(node);
        if (ts.isArrowFunction(arrow) && !ts.isBlock(arrow.body)) {
          checkGiven(node, arrow.body, arrow.type);
        }
      },
      VariableDeclarator(node) {
        const variable = typed(node);
        if (ts.isVariableDeclaration(variable) && variable.initializer !== undefined) {
          checkGiven(node, variable.initializer, variable.type);
        }
      },
      'AssignmentExpression[operator="="]'(node: Node) {
        const given = typed(node);
        if (ts.isBinaryExpression(given)) {
          checkGiven(node, given.right, from.assignedType(given.left));
        }
      },
      CallExpression(node) {
        const call = typed(node);
        const key = ts.isCallExpression(call) ? call.arguments[0] : undefined;
        if (ts.isCallExpression(call) && key !== undefined) {
          checkGiven(node, key, from.stateType(call));
        }
        if (ts.isCallExpression(call)) {
          call.arguments.forEach((argument, index) => {
            checkGiven(node.arguments[index] ?? node, argument, from.parameterType(call, index));
          });
        }
        if (ts.isCallExpression(call) && key !== undefined && !ts.isStringLiteral(key)) {
          if (from.isTranslate(call.expression)) checkKey(node, key);
        }
      },
      'JSXAttribute[name.name="i18nKey"]'(node: Node) {
        const attribute = typed(node) as ts.JsxAttribute;
        const value = attribute.initializer;
        if (value !== undefined && ts.isJsxExpression(value) && value.expression !== undefined) {
          checkKey(node, value.expression);
        }
      },
      "MemberExpression[computed=true]"(node: Node & Rule.NodeParentExtension) {
        const access = typed(node);
        if (!ts.isElementAccessExpression(access)) return;
        const key = access.argumentExpression;
        if (ts.isLiteralExpression(key) || !from.isMap(access.expression)) return;
        if (!from.mayIndex(key, access.expression)) {
          context.report({ node, message: LOOKUP_MESSAGE });
        }
      },
      "ObjectPattern > Property[computed=true]"(node: Node) {
        const binding = typed(node);
        const name = ts.isBindingElement(binding) ? binding.propertyName : undefined;
        if (name !== undefined && ts.isComputedPropertyName(name) && !from.isOwn(name.expression)) {
          context.report({ node, message: LOOKUP_MESSAGE });
        }
      },
    };
  },
};
