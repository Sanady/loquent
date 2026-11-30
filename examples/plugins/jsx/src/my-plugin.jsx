// A JSX plugin: built with vite.config.js, then copied into plugins_dir as my-plugin.js.
import { useState } from "react";

function Hello() {
  const [count, setCount] = useState(0);
  return (
    <button type="button" className="lq-btn" onClick={() => setCount((n) => n + 1)}>
      Clicked {count} times
    </button>
  );
}

export default function setup(lq) {
  lq.registerPart("empty-state", ({ Default, ...props }) => (
    <>
      <Default {...props} />
      <Hello />
    </>
  ), { mode: "wrap" });
}
