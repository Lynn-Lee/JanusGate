import js from '@eslint/js';
import globals from 'globals';
import reactHooks from 'eslint-plugin-react-hooks';
import reactRefresh from 'eslint-plugin-react-refresh';
import tseslint from 'typescript-eslint';

export default tseslint.config(
  { ignores: ['dist', 'coverage', 'node_modules'] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ['**/*.{ts,tsx}'],
    languageOptions: {
      ecmaVersion: 2022,
      globals: globals.browser
    },
    plugins: {
      'react-hooks': reactHooks,
      'react-refresh': reactRefresh
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      'react-refresh/only-export-components': 'off',
      'no-restricted-syntax': ['error', {
        selector: "CallExpression[callee.object.name='Modal'][callee.property.name=/^(confirm|warning|error|info|success)$/]",
        message: 'Use useConfirm or ConfirmAction for contextual feedback.'
      }]
    }
  },
  {
    files: ['src/pages/**/*.{ts,tsx}'],
    rules: {
      'no-restricted-imports': ['error', {
        paths: [{ name: 'antd', importNames: ['Table'], message: 'Use DataTable from ui.' }],
        patterns: ['antd/es/table/Table', 'antd/lib/table/Table']
      }]
    }
  }
);
