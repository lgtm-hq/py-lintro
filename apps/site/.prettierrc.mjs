import root from '../../.prettierrc.json' with { type: 'json' };

export default {
  ...root,
  overrides: [
    ...root.overrides,
    {
      files: '*.astro',
      options: { plugins: ['prettier-plugin-astro'], parser: 'astro' },
    },
  ],
};
