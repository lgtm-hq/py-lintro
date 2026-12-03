// Public reader contract, without product values or runtime fallback data.
// Builds still require product-snapshot.py to generate the actual JSON module.
interface Tool {
  name: string;
  description: string;
  fixes: boolean;
  types: string;
  advisory: boolean;
  source: string;
  line: number;
  patterns: string[];
  nativeConfigs: string[];
}

interface Command {
  name: string;
  summary: string;
  help: string;
  usage: string;
  aliases: string[];
  children: string[];
  source: string;
  line: number;
  options: {
    flags: string[];
    kind: string;
    type: string;
    required: boolean;
    multiple: boolean;
    help: string;
    choices: string[];
    default: string;
  }[];
}

declare const snapshot: {
  ref: string;
  version: string;
  tools: Tool[];
  commands: Command[];
};
export default snapshot;
