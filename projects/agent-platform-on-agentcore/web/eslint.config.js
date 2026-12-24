import js from "@eslint/js";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: [".next", ".next-sandbox", "node_modules"] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    plugins: {
      "react-hooks": reactHooks,
    },
    rules: {
      // Only the two rules v5's `recommended` carried. v7's `recommended` also
      // turns on the React Compiler rules (set-state-in-effect, refs, purity,
      // ...), which flag ~90 existing patterns; those are a separate cleanup.
      "react-hooks/rules-of-hooks": reactHooks.configs.recommended.rules["react-hooks/rules-of-hooks"],
      "react-hooks/exhaustive-deps": reactHooks.configs.recommended.rules["react-hooks/exhaustive-deps"],
      "@typescript-eslint/no-explicit-any": 0,
      "@typescript-eslint/no-unused-vars": [
        "error",
        { args: "none", argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
      ],
    },
  }
);
