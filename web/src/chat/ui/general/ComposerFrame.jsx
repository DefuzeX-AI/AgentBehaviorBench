// The message box's outer frame, shared by every composer.
//
// The frame owns the look and the parts every Agent gets: the add button and
// other page tools (`tools`), notes about named uploads (`notes`) and the error
// line. A composer puts its own input in `children` and its send control in
// `actions`, so an Agent's composer can replace the text box with a form while
// the box around it stays the same.
export default function ComposerFrame({ children, error, tools, notes, actions }) {
  return <div className="chat-composer">
    {children}
    {error && <div className="chat-composer-error">{error}</div>}
    {notes}
    <div className="chat-composer-bar">{tools}{actions}</div>
  </div>;
}
