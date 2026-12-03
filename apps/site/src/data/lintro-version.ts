import snapshot from '../generated/product-facts.json';
/** The release the site documents, extracted from the frozen product source. */
export const LINTRO_VERSION = snapshot.version;
export const PYTHON_REQUIREMENT = snapshot.requiresPython;
