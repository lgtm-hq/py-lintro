// Type contract only: runtime facts are emitted by product-snapshot.py.
// Allows standalone type checking before the build generates its JSON inputs.
declare const facts: {
  version: string;
  requiresPython: string;
  mcpTools: string[];
};
export default facts;
