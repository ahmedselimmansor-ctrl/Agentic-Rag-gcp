import { useEffect, useRef } from "react";

export default function useClickOutside(ref, onOutside) {
  const cb = useRef(onOutside);
  cb.current = onOutside;
  useEffect(() => {
    function handler(e) {
      if (ref.current && !ref.current.contains(e.target)) cb.current();
    }
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [ref]);
}
