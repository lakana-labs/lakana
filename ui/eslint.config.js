// The lint rules of the interface (docs/agent/conventions.md, "The ui/ project").
import js from "@eslint/js";
import jsdoc from "eslint-plugin-jsdoc";
import jsxA11y from "eslint-plugin-jsx-a11y";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";
import { defineConfig } from "eslint/config";
import tseslint from "typescript-eslint";

import { noLiteralText } from "./build/no-literal-text.ts";
import { openValues } from "./build/open-values.ts";

// The interface's own rules.
const lakana = { rules: { "no-literal-text": noLiteralText, "open-values": openValues } };

const SERVER_ONLY_THROUGH_API =
  "Only ui/src/api/ talks to the server (the REST API is the only way in)";

const NETWORK_GLOBALS = ["fetch", "XMLHttpRequest", "WebSocket", "EventSource"].map((name) => ({
  name,
  message: SERVER_ONLY_THROUGH_API,
}));

// The config files and scripts run in Node, so `globals.node` stays on; ui/src/ runs in the
// browser, where these do not exist (Vite does not polyfill them).
const NODE_GLOBALS = ["process", "Buffer"].map((name) => ({
  name,
  message:
    "ui/src/ runs in the browser, which has no Node globals; use import.meta.env or Uint8Array.",
}));

// Untrusted text (file contents, names, preview values) is rendered as text nodes only
// (docs/agent/security.md, Preview and Defined in). eslint-plugin-react is not installed, so the
// HTML sinks are banned by syntax; scripts/lint-ban.test.ts proves each selector fires.
const TEXT_NODES_ONLY = "Render text nodes only (docs/agent/security.md, Preview and Defined in)";
const HTML_KEYS = "/^(dangerouslySetInnerHTML|innerHTML|outerHTML|srcdoc|srcDoc)$/";
const RAW_HTML = [
  "JSXAttribute[name.name=/^(dangerouslySetInnerHTML|srcDoc|srcdoc)$/]",
  // A props or options object (createElement's, Object.assign's), by name or quoted; a
  // destructuring pattern only reads, so it is left alone.
  `ObjectExpression > Property[key.name=${HTML_KEYS}]`,
  `ObjectExpression > Property[key.value=${HTML_KEYS}]`,
  "AssignmentExpression > MemberExpression.left[property.name=/^(innerHTML|outerHTML)$/]",
  "AssignmentExpression > MemberExpression.left[computed=true][property.value=/^(innerHTML|outerHTML)$/]",
  "CallExpression[callee.property.name=/^(insertAdjacentHTML|createContextualFragment|parseFromString|setHTMLUnsafe)$/]",
  "CallExpression[callee.object.name='document'][callee.property.name=/^(write|writeln)$/]",
].map((selector) => ({ selector, message: TEXT_NODES_ONLY }));

// The TSDoc tags jsdoc does not know by itself.
const TSDOC_TAGS = [
  "alpha",
  "beta",
  "decorator",
  "defaultValue",
  "eventProperty",
  "experimental",
  "label",
  "packageDocumentation",
  "privateRemarks",
  "remarks",
  "sealed",
  "typeParam",
  "virtual",
];

const requireJsdoc = {
  "jsdoc/require-jsdoc": [
    "error",
    {
      publicOnly: true,
      require: {
        FunctionDeclaration: true,
        ArrowFunctionExpression: true,
        ClassDeclaration: true,
        MethodDefinition: true,
      },
      contexts: [
        "TSInterfaceDeclaration",
        "TSTypeAliasDeclaration",
        "TSPropertySignature",
        "TSEnumDeclaration",
      ],
    },
  ],
  "jsdoc/check-tag-names": ["error", { definedTags: TSDOC_TAGS }],
  // TSDoc style: a blank line between the summary and the tags, none between tags.
  "jsdoc/tag-lines": ["error", "never", { startLines: 1 }],
};

export default defineConfig(
  // scripts/lint-fixtures/ holds the violations scripts/lint-ban.test.ts lints on purpose.
  {
    ignores: [
      "coverage/",
      "test-results/",
      "playwright-report/",
      "node_modules/",
      "scripts/lint-fixtures/",
    ],
  },
  js.configs.recommended,
  tseslint.configs.strictTypeChecked,
  {
    languageOptions: {
      parserOptions: {
        projectService: { allowDefaultProject: ["eslint.config.js"] },
        tsconfigRootDir: import.meta.dirname,
      },
      globals: { ...globals.browser, ...globals.node },
    },
  },
  reactHooks.configs.flat.recommended,
  jsxA11y.flatConfigs.strict,
  // TSDoc on every export and every props member; JavaScript files carry their types in JSDoc.
  {
    ...jsdoc.configs["flat/recommended-typescript-error"],
    files: ["**/*.{ts,tsx}"],
    rules: { ...jsdoc.configs["flat/recommended-typescript-error"].rules, ...requireJsdoc },
  },
  {
    ...jsdoc.configs["flat/recommended-typescript-flavor-error"],
    files: ["**/*.{js,mjs}"],
    rules: { ...jsdoc.configs["flat/recommended-typescript-flavor-error"].rules, ...requireJsdoc },
  },
  {
    rules: {
      "no-restricted-globals": ["error", ...NETWORK_GLOBALS],
      "no-restricted-syntax": ["error", ...RAW_HTML],
      "no-restricted-properties": [
        "error",
        { object: "window", property: "fetch", message: SERVER_ONLY_THROUGH_API },
        { object: "globalThis", property: "fetch", message: SERVER_ONLY_THROUGH_API },
        { object: "navigator", property: "sendBeacon", message: SERVER_ONLY_THROUGH_API },
      ],
      "no-restricted-imports": [
        "error",
        {
          paths: ["axios", "ky", "ofetch", "superagent"].map((name) => ({
            name,
            message: `${SERVER_ONLY_THROUGH_API}; it uses fetch, not ${name}.`,
          })),
        },
      ],
    },
  },
  {
    files: ["src/**"],
    rules: { "no-restricted-globals": ["error", ...NETWORK_GLOBALS, ...NODE_GLOBALS] },
  },
  {
    files: ["src/api/**"],
    rules: {
      "no-restricted-globals": ["error", ...NODE_GLOBALS],
      "no-restricted-properties": "off",
    },
  },
  // Text a person reads comes from i18next (docs/agent/conventions.md, "Every string the user sees
  // goes through i18next"); tests may write what they like. The fixtures are linted on purpose by
  // scripts/lint-ban.test.ts.
  {
    files: ["src/**/*.tsx", "scripts/lint-fixtures/*.tsx"],
    ignores: ["src/**/*.test.tsx", "src/test/**"],
    plugins: { lakana },
    rules: { "lakana/no-literal-text": "error" },
  },
  // A value the server may add to is looked up only behind a check that the interface knows it
  // (docs/agent/conventions.md, "Values").
  {
    files: ["src/**/*.{ts,tsx}", "scripts/lint-fixtures/open-values-*.tsx"],
    ignores: ["src/**/*.test.{ts,tsx}", "src/test/**"],
    plugins: { lakana },
    rules: { "lakana/open-values": "error" },
  },
  {
    // eslint-plugin-jsx-a11y ships no types, so its config is `any` in this one file.
    files: ["eslint.config.js"],
    rules: {
      "@typescript-eslint/no-unsafe-argument": "off",
      "@typescript-eslint/no-unsafe-assignment": "off",
      "@typescript-eslint/no-unsafe-member-access": "off",
    },
  },
);
