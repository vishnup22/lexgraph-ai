import { useState } from "react";
import { DocumentPicker, type PickedDocument } from "../components/DocumentPicker";
import { Section } from "../components/ui";
import { SearchPage } from "./SearchPage";

/** The public corpus: search passages, open the reader, compare two documents. */
export function LibraryPage() {
  return (
    <div>
      <h1 className="text-xl font-semibold">Library</h1>
      <Section title="Search">
        <SearchPage />
      </Section>
      <Section title="Compare two documents">
        <CompareForm />
      </Section>
    </div>
  );
}

export function CompareForm() {
  const [left, setLeft] = useState<PickedDocument | null>(null);
  const [right, setRight] = useState<PickedDocument | null>(null);
  return (
    <div className="grid gap-2 md:grid-cols-2">
      <DocumentPicker label="Earlier version" picked={left} onPick={setLeft} />
      <DocumentPicker label="Later version" picked={right} onPick={setRight} />
      {left && right && (
        <a
          className="w-fit rounded bg-stone-800 px-3 py-1 text-white"
          href={`#/compare?left=${encodeURIComponent(left.versionId)}&right=${encodeURIComponent(right.versionId)}`}
        >
          Compare
        </a>
      )}
    </div>
  );
}
