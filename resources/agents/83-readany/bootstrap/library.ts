// Node-side equivalents of the file picker and original-file content provider.
import { createHash } from "node:crypto";
import { readdir, readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { basename, extname, join } from "node:path";
import { getBook, insertBook } from "/opt/agent/agent/packages/core/src/db/database.ts";
import { TxtToEpubConverter } from "/opt/agent/agent/packages/core/src/utils/txt-to-epub.ts";
import { inspectEpubBytes, resolvePackagePath, withEpubPackageResourceReader } from "/opt/agent/agent/packages/core/src/epub/inspect.ts";
import { setFallbackContentProvider } from "/opt/agent/agent/packages/core/src/ai/fallback-content-service.ts";

const requireCore = createRequire("/opt/agent/agent/packages/core/package.json");
const { DOMParser } = requireCore("@xmldom/xmldom");
const addedFiles = "/opt/agent/home";

async function* textFiles(directory) {
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) yield* textFiles(path);
    else if (entry.isFile() && extname(entry.name).toLowerCase() === ".txt") yield path;
  }
}

async function importText(path, platform) {
  const bytes = await readFile(path);
  const filename = basename(path);
  const fileHash = createHash("sha256").update(bytes).digest("hex");
  const id = createHash("sha256").update(filename).update("\0").update(fileHash).digest("hex");
  const existing = await getBook(id);
  if (existing) return existing;

  const converted = await new TxtToEpubConverter().convertToBytes({ file: new File([bytes], filename) });
  const dataDir = await platform.getDataDir();
  const filePath = `books/${id}.epub`;
  await platform.mkdir(join(dataDir, "books"));
  await platform.writeFile(join(dataDir, filePath), converted.epubBytes);
  const book = {
    id, fileHash, filePath, format: "epub", addedAt: Date.now(),
    meta: { title: converted.bookTitle, author: "", language: converted.language, totalChapters: converted.chapterCount },
    progress: 0, vectorizeProgress: 0, isVectorized: false, tags: [],
  };
  await insertBook(book);
  console.error("Imported ReadAny TXT:", filename, "chapters:", converted.chapterCount);
  return book;
}

export async function activeAttachment(platform, input) {
  if (!(await platform.exists(addedFiles))) return null;
  const books = new Map();
  for await (const path of textFiles(addedFiles)) {
    const book = await importText(path, platform);
    books.set(book.id, book);
  }
  if (!books.size) return null;

  setFallbackContentProvider({
    async getChapters(book) {
      const bytes = await platform.readFile(join(await platform.getDataDir(), book.filePath));
      const { spine, toc } = await inspectEpubBytes(bytes);
      return withEpubPackageResourceReader(bytes, async ({ packageDir, readTextEntry }) => {
        const chapters = [];
        for (const item of spine.items) {
          const xml = await readTextEntry(resolvePackagePath(packageDir, item.href));
          if (!xml) throw new Error("Missing EPUB chapter: " + item.href);
          const doc = new DOMParser().parseFromString(xml, "application/xml");
          const body = doc.getElementsByTagName("body").item(0);
          if (!body) throw new Error("Missing chapter body: " + item.href);
          // ReadAny's TXT converter writes a heading followed by paragraph elements.
          const content = Array.from(body.getElementsByTagName("p"), p => p.textContent).join("\n");
          const title = toc.items.find(entry => entry.href === item.href)?.label
            || doc.getElementsByTagName("title").item(0)?.textContent;
          chapters.push({ index: chapters.length, title: title || item.idref, content });
        }
        return chapters;
      });
    },
  });
  if (books.size === 1) return books.values().next().value;
  const questions = [input.text, ...input.history.filter(m => m.role === "user").map(m => m.content).reverse()];
  for (const question of questions) {
    const matches = [...books.values()].filter(b => question.toLowerCase().includes(b.meta.title.toLowerCase()));
    if (matches.length) return matches.length === 1 ? matches[0] : null;
  }
  return null;
}
