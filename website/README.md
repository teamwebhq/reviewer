# The documentation site

[Hugo](https://gohugo.io/) with the [Hextra](https://imfing.github.io/hextra/) theme. You need Hugo (extended) and Go.

```sh
hugo server
```

- `content/docs/`: the pages. Folders and `weight` make the sidebar.
- `assets/images/`: pictures of the web UI, each as `<name>-light.webp` and `<name>-dark.webp`, at twice their size. Use them with `{{< pic name="…" alt="…" >}}`. They show made-up data (`acme/stockroom`). Never use a real repository, name, address or token.
- `layouts/_shortcodes/`: `pic`, `thread` and `say` for conversations, and the diagrams.
- `.docwriter/manifest.yaml`: which source files each page describes, so that it is easy to see what is out of date.

Railway builds it with Railpack: `railpack.json` has the versions, and `Staticfile` says that the site is in `public/`.
