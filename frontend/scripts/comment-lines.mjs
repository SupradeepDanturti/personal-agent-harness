import { parse, parseExpression } from "@babel/parser";
import { readFileSync } from "node:fs";

function commentLines({ name, extension, source }) {
  const plugins = [];
  if (["ts", "tsx", "mts", "cts"].includes(extension)) plugins.push(["typescript", { dts: name.endsWith(".d.ts") }]);
  if (["js", "jsx", "tsx"].includes(extension)) plugins.push("jsx");
  const parser = extension.startsWith("json") ? parseExpression : parse;
  const tree = parser(source, { sourceFilename: name, sourceType: "unambiguous", plugins, attachComment: false });
  return tree.comments
    .filter(comment => !/^\/\s*<reference\s+(types|path|lib)=["'][^"']+["']\s*\/>$/.test(comment.value.trim()))
    .map(comment => comment.loc.start.line);
}

const inputs = JSON.parse(readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(inputs.map(commentLines)));
