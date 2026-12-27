// adapters/claude_seo_adapter/shim/ahrefs-mcp.mjs
// Starts Ahrefs' own MCP server (@ahrefs/mcp 0.0.11, unchanged: this file's first argument) on the
// person's Ahrefs account. The server reads its key as API_KEY; claude-seo's installer saves it as
// AHREFS_API_TOKEN, which the server does not read, and Haskap's account holds it as
// AHREFS_API_KEY. Used by the manifest's pack.mcp ahrefs.
import { pathToFileURL } from "node:url";

process.env.API_KEY = process.env.AHREFS_API_KEY || process.env.AHREFS_API_TOKEN || "";
await import(pathToFileURL(process.argv[2]).href);
