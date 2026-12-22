"use strict";
// One function per screen. Each asks the app for what it needs and builds the page with h().
// Text always goes in as text, never as HTML, because file names can contain anything.

const token = location.hash.slice(1);
const main = document.getElementById("main"), nav = document.getElementById("nav");
const dialog = document.getElementById("dialog"), toastBox = document.getElementById("toast");
let state = {}, screen = "home", drawing = 0;

async function call(name, args = {}) {
  let reply;
  try {
    reply = await (await fetch("/api/" + name, { method: "POST", headers: { "X-Token": token }, body: JSON.stringify(args) })).json();
  } catch {
    throw new Error("Photo Organizer has closed. Open it again to carry on.");
  }
  if (reply.error) throw new Error(reply.error);
  return reply.result;
}

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key in el && key !== "list") el[key] = value;
    else if (value !== false && value != null) el.setAttribute(key, value === true ? "" : value);
  }
  el.append(...children.flat(9).filter(c => c != null && c !== false));
  return el;
}

const p = (text, cls = "") => h("p", { className: cls }, text);
const number = n => n.toLocaleString();
const plural = (n, one, many = one + "s") => `${number(n)} ${n === 1 ? one : many}`;
const gigabytes = b => b < 1e9 ? `${Math.max(1, Math.round(b / 1e6))} MB` : `${(b / 1e9).toFixed(1)} GB`;
const lastPart = path => path.split(/[\\/]/).filter(Boolean).pop() || path;

// A button that can't be pressed twice, and that shows what went wrong.
function button(label, action, cls = "") {
  return h("button", { type: "button", className: cls, onclick: async e => {
    const b = e.currentTarget;
    b.disabled = true;
    try { await action(b); } catch (error) { toast(error.message); } finally { b.disabled = false; }
  } }, label);
}

let toastTimer;
function toast(text) {
  const box = dialog.open ? dialog.querySelector(".problem") : null;
  if (box) { box.textContent = text; box.hidden = false; return; }
  toastBox.textContent = text;
  toastBox.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastBox.hidden = true, 7000);
}

// Shows a dialog. fill(close) returns its contents; the promise gives whatever close() was given.
function ask(fill) {
  return new Promise(resolve => {
    const close = value => { dialog.onclose = null; dialog.close(); resolve(value); };
    dialog.onclose = () => resolve(undefined);
    dialog.replaceChildren(...[fill(close)].flat(9), h("p", { className: "problem ask card", hidden: true, role: "alert" }));
    if (!dialog.open) dialog.showModal();
  });
}

const confirm = (title, text, yes) => ask(close => [h("h1", {}, title), p(text),
  h("div", { className: "row top" }, button(yes, () => close(true), "main"), button("Cancel", () => close(false)))]);

// --- Choosing a folder ---

function chooseFolder(title, hint, start = null) {
  return ask(close => {
    const body = h("div");
    async function show(path) {
      const here = await call("folders", { path });
      body.replaceChildren(
        h("div", { className: "row" },
          here.path && button("Back", () => show(here.parent)),
          h("b", { className: "grow path" }, here.path || "Where should we look?")),
        h("div", { className: "scroll" }, h("ul", { className: "list" },
          here.folders.map(f => h("li", {}, h("button", { type: "button", className: "whole", onclick: () => show(f.path).catch(e => toast(e.message)) }, f.name))),
          !here.folders.length && h("li", { className: "quiet" }, "No folders inside this one."))),
        h("div", { className: "row" },
          here.path && button("Use this folder", () => close(here.path), "main"),
          here.path && button("New folder", async () => {
            const name = h("input", { type: "text", "aria-label": "Name of the new folder", placeholder: "Name of the new folder" });
            const row = h("div", { className: "row top" }, h("div", { className: "grow" }, name),
              button("Make it", async () => show((await call("new_folder", { path: here.path, name: name.value })).path)));
            body.append(row);
            name.focus();
          }),
          button("Cancel", () => close())));
    }
    show(start).catch(() => show(null));
    return [h("h1", {}, title), p(hint, "quiet"), body];
  });
}

// --- Guided setup ---

const OPTIONS = [
  ["rename_files", "Name photos by date and time", "IMG_0412.JPG becomes 2009-06-14_153022.jpg, so they sort in order anywhere."],
  ["save_dates_in_photos", "Save corrected dates inside the photos", "Only in the copies. Other photo apps will then show the right date too."],
  ["preselect_events", "Suggest albums from folder names", "A folder called “2009-06 Lake Trip” starts out as an album. You can change them all."],
  ["suggest_events", "Point out possible events", "Finds days with many more photos than usual, such as a trip or a party, so you can name them."],
  ["flag_date_conflicts", "Ask when a photo's dates disagree", "For example, the camera says 2004 but the folder says 2003."],
  ["hold_unsure_dates", "Hold photos back until their date is settled", "When off, they go in a folder called “Date Unknown”."],
  ["find_damaged", "Look for damaged photos", "Finds photos that are cut short or don't open, and any good copies of them."],
  ["find_similar", "Look for similar photos", "Finds smaller or turned copies, and several shots of the same moment. You choose which to keep."],
  ["find_junk", "Look for things that aren't really photos", "Such as screenshots, tiny pictures from websites and blank shots. Nothing is removed unless you agree."],
  ["use_ai", "Use AI to spot receipts, documents and memes", "Downloads 99 MB once. It runs on this computer, and your photos are never sent anywhere. Adds about an hour for every 40,000 photos."],
  ["convert_heic", "Add a JPG beside each iPhone photo", "HEIC photos don't open on some computers. The original is kept too, so this uses more space."],
  ["copy_sidecars", "Keep the small files that belong with photos", "Edits from Apple and Adobe apps, and details from Google Photos."],
  ["camera_in_names", "Add the camera to each name", "Such as 2009-06-14_153022_Canon-S230.jpg."],
];

const OPTIONAL = ["use_ai", "convert_heic", "camera_in_names"];  // off unless asked for, so setup points them out

function optionList(values, change, wanted = () => true) {
  const possible = { use_ai: state.aiPossible, convert_heic: state.heicPossible };
  return OPTIONS.filter(([key]) => possible[key] !== false && wanted(key)).map(([key, title, text]) => h("label", { className: "option" },
    h("input", { type: "checkbox", id: key, checked: values[key], onchange: e => change(key, e.target.checked) }),
    h("span", {}, title, h("small", {}, text))));
}

function layoutPicker(value, change) {
  const text = { albums: ["Albums and months", "2009 / 2009-06-14 Lake Trip, and 2009 / 2009-06 June for the rest"],
    month: ["Months", "2009 / 2009-06 June"], year: ["Years", "2009"] };
  return Object.entries(text).map(([key, [title, example]]) => h("label", { className: "option" },
    h("input", { type: "radio", name: "layout", value: key, checked: value === key, onchange: () => change("layout", key) }),
    h("span", {}, title, h("small", {}, example))));
}

function setup() {
  const defaults = { layout: "albums", rename_files: true, save_dates_in_photos: true, preselect_events: true, suggest_events: true,
    flag_date_conflicts: true, hold_unsure_dates: true, copy_sidecars: true, camera_in_names: false,
    find_damaged: true, find_similar: true, find_junk: true, use_ai: false, convert_heic: false };
  const plan = { sources: [], library: null, place: null, settings: defaults };
  const choose = (key, value) => plan.settings[key] = value;
  let step = 0;
  nav.hidden = true;

  const steps = [
    () => [h("h1", {}, "Let's sort out your photos"),
      p("Photo Organizer gathers photos from messy folders into one tidy library, sorted by date and album."),
      h("div", { className: "card good" }, h("h3", {}, "Your originals are never changed"),
        p("Photos are copied, and every copy is checked against the original. You'll see the result before anything is copied, and you can undo it.")),
      p("Everything stays on this computer.", "quiet"),
      state.problem && h("div", { className: "card ask" }, h("h3", {}, "Your library couldn't be opened"), p(state.problem),
        button("Try again", () => openLibrary(state.lastLibrary))),
      state.libraries.length > 0 && [h("h2", {}, "Your libraries"), libraryList()],
      state.libraries.length > 0 && h("h2", {}, "Start a new library"),
      actions("Get started"),
      button("I already have a tidy library", openExisting, "link"),
      state.library && button("Go back to the open library", () => go("home"), "link")],

    () => [h("h1", {}, "Where are the messy photos?"),
      p("Add every folder that has photos in it. Folders inside them are included, so one or two big ones are often enough."),
      h("ul", { className: "list" }, plan.sources.map(path => h("li", {}, h("span", { className: "grow path" }, path),
        button("Remove", () => { plan.sources = plan.sources.filter(s => s !== path); draw(); })))),
      button(plan.sources.length ? "Add another folder" : "Add a folder", async () => {
        const path = await chooseFolder("Choose a messy folder", "Open the folder that has the photos, then press “Use this folder”.");
        if (path && !plan.sources.includes(path)) plan.sources.push(path);
        draw();
      }, plan.sources.length ? "" : "main"),
      actions("Next", plan.sources.length > 0)],

    () => [h("h1", {}, "Where should the tidy library go?"),
      p("Pick a place with plenty of room, since this is a second copy. A new, empty folder is best."),
      plan.library && h("div", { className: "card" }, h("b", { className: "path" }, plan.library),
        p(`${gigabytes(plan.place.free)} free on that drive.`, "quiet"),
        plan.place.isLibrary && p("There's already a tidy library here. New photos will be added to it."),
        plan.place.hasOtherFiles && p("This folder already has other things in it. They won't be touched, but an empty folder would be neater.")),
      button(plan.library ? "Choose a different place" : "Choose a place", async () => {
        const path = await chooseFolder("Choose a place for the library", "Open where it should go, then make a new folder for it.");
        if (path) { plan.place = await call("look_at_place", { path }); plan.library = path; }
        draw();
      }, plan.library ? "" : "main"),
      actions("Next", !!plan.library)],

    () => [h("h1", {}, plan.place.isLibrary ? "Ready to look" : "How would you like it?"),
      plan.place.isLibrary ? p("This library keeps the settings it already has. You can change them in Settings.") : [
        p("These suit most people. You can change them later in Settings."),
        h("h2", {}, "Sort photos into"), layoutPicker(plan.settings.layout, choose),
        h("h2", {}, "Extras"), optionList(plan.settings, choose, key => OPTIONAL.includes(key)),
        h("details", { className: "card" }, h("summary", {}, "More options, already on for you"), optionList(plan.settings, choose, key => !OPTIONAL.includes(key)))],
      h("div", { className: "row top" }, button("Look through my photos", async () => {
        await call("open_library", { path: plan.library, sources: plan.sources, settings: plan.settings });
        await run("scan");
      }, "main"), button("Back", () => { step--; draw(); })), p("This only looks. Nothing is copied yet.", "quiet small")],
  ];

  function actions(label, ready = true) {
    return h("div", { className: "row top" }, h("button", { type: "button", className: "main", disabled: !ready, onclick: () => { step++; draw(); } }, label),
      step > 0 && button("Back", () => { step--; draw(); }));
  }
  function draw() {
    main.replaceChildren(h("ol", { className: "steps", "aria-label": `Step ${step + 1} of ${steps.length}` },
      steps.map((_, i) => h("li", { className: i <= step ? "done" : "" }))), ...steps[step]().flat(9).filter(Boolean));
    main.scrollTop = 0;
  }
  draw();
}

async function openExisting() {
  const path = await chooseFolder("Open a tidy library", "Choose the folder that Photo Organizer made before.");
  if (!path) return;
  if (!(await call("look_at_place", { path })).isLibrary) throw new Error("That folder isn't a library made by Photo Organizer.");
  await openLibrary(path);
}

async function openLibrary(path) {
  await call("open_library", { path, existing: true });
  tab = null;
  await start();
}

// Every library opened before, to switch between them.
const libraryList = () => h("ul", { className: "list" }, state.libraries.map(l => h("li", {}, h("div", { className: "grow" }, h("b", {}, l.name),
  h("div", { className: "small quiet path" }, l.found ? l.path : `${l.path}. Can't be found right now. If it's on a drive, plug it in.`)),
  l.path === state.library ? h("span", { className: "quiet" }, "Open now") : [button("Open", () => openLibrary(l.path)),
    button("Forget", async () => {
      if (!await confirm("Take this library off the list?", "Only the list changes. The library and its photos aren't touched, and you can open it again later.", "Take it off")) return;
      await call("forget_library", { path: l.path });
      state = await call("state");
      if (state.library) await go(); else setup();
    })])));

// --- Screens ---

const SCREENS = {
  home: ["Overview", home], dates: ["Dates", datesScreen, () => state.counts?.waiting], albums: ["Albums", albumsScreen],
  cleanUp: ["Clean up", cleanUpScreen],
  preview: ["Preview and copy", previewScreen], check: ["Check", checkScreen], settings: ["Settings", settingsScreen],
};

async function go(name = screen) {
  const ticket = ++drawing;
  toastBox.hidden = true;
  const place = name === screen ? main.scrollTop : 0;  // stay put after answering something
  screen = name;
  state = await call("state");
  if (state.job) return watch();
  if (!state.library) return setup();
  drawNav();
  let content;
  try { content = await SCREENS[name][1](); }
  catch (error) { content = [h("h1", {}, SCREENS[name][0]), h("div", { className: "card ask" }, p(error.message)), button("Scan again", () => run("scan"), "main")]; }
  if (ticket !== drawing) return;  // the user has moved on
  main.replaceChildren(...content.flat(9).filter(c => c != null && c !== false));
  main.scrollTop = place;
}

function drawNav() {
  nav.hidden = false;
  nav.replaceChildren(h("div", { className: "brand" }, h("img", { src: "icon.svg", alt: "" }), h("span", {}, "Photo Organizer", h("small", { className: "path" }, lastPart(state.library)))),
    ...Object.entries(SCREENS).map(([key, [label, , badge]]) => {
      const count = badge && badge();
      return h("button", { type: "button", className: key === "settings" ? "end" : "", "aria-current": key === screen ? "page" : null,
        disabled: !state.scanned && !["home", "settings"].includes(key), onclick: () => go(key).catch(e => toast(e.message)) },
      label, count ? h("span", { className: "badge", title: "waiting for you" }, number(count)) : null);
    }));
}

function next(title, text, label, action) {
  return h("div", { className: "next" }, h("div", {}, h("h2", {}, title), p(text)), button(label, action, "main"));
}

const figure = (n, label) => h("div", {}, h("b", {}, number(n)), label);

function home() {
  const c = state.counts;
  let step;
  if (!state.sources.length) step = next("Add a folder", "Choose the folders that have your messy photos.", "Choose folders", () => go("settings"));
  else if (!state.scanned) step = next("Look through your photos", "This finds every photo and works out when it was taken. Nothing is copied yet.", "Start looking", () => run("scan"));
  else if (state.incomingNew) step = next(`${plural(state.incomingNew, "new file")} in your incoming folder`, "Look through them to add them to your library.", "Look through them", () => run("scan"));
  else if (c.waiting) step = next(`${plural(c.waiting, "photo needs", "photos need")} a date`, "The clues disagree, or there aren't any. You can often answer for a whole folder at once.", "Look at the dates", () => go("dates"));
  else if (c.ready) step = next(`${plural(c.ready, "file is", "files are")} ready to copy`, "Check the albums if you like, then see where everything will go.", "See the preview", () => go("preview"));
  else step = next("Everything is sorted", "Added new photos to your folders? Look again and they'll be picked up.", "Look for new photos", () => run("scan"));
  return [h("h1", {}, "Your photos"), step,
    c && h("div", { className: "figures" }, figure(c.found, "photos and videos found"), figure(state.copied, "files in your library"),
      figure(c.duplicates, "extra copies skipped"), figure(c.albums, c.albums === 1 ? "album" : "albums")),
    c?.waiting > 0 && c.ready > 0 && p(`You don't have to do the dates first. ${plural(c.ready, "file is", "files are")} ready to copy now, and the rest can wait.`),
    c?.misplaced > 0 && h("div", { className: "card ask" }, h("h3", {}, `${plural(c.misplaced, "photo", "photos")} in the library would go somewhere else now`),
      p("You've changed a date, album, setting or choice since they were copied."), button("Move them now", () => run("move"))),
    state.zips.length > 0 && h("div", { className: "card ask" }, h("h3", {}, `${plural(state.zips.length, ".zip file")} found in your folders`),
      p("Google Takeout and iCloud give you photos this way. They need unpacking before the photos inside can be seen."),
      button("Choose what to unpack", () => unpackDialog(state.zips))),
    c?.cleanUp > 0 && h("div", { className: "card" }, h("h3", {}, "You could tidy up a little"),
      p(`There ${c.cleanUp === 1 ? "is 1 suggestion" : `are ${number(c.cleanUp)} suggestions`}, such as extra copies of the same picture. It's optional.`), button("See the suggestions", () => go("cleanUp"))),
    c?.events > 0 && h("div", { className: "card" }, h("h3", {}, `${plural(c.events, "group")} of photos might be ${c.events === 1 ? "an event" : "events"}`),
      p("Name a trip or party to give it its own folder. It's optional."), button("Have a look", async () => { await go("albums"); document.getElementById("events")?.scrollIntoView(); })),
    h("h2", {}, "Folders being organized"),
    h("ul", { className: "list" }, state.sources.map(s => h("li", { className: "path" }, s))),
    h("div", { className: "row" }, state.scanned && button("Look for new photos", () => run("scan")), button("Add a phone export", () => unpackDialog()),
      button("Open the library folder", () => call("show_folder")))];
}

// Unpacks .zip files from Google or Apple. Without a list, asks where they are.
async function unpackDialog(paths) {
  let found, target;
  const read = async path => { const r = await call("zips_in", { path }); target = r.target; return r.zips; };
  if (paths) {
    const folders = [...new Set(paths.map(path => path.slice(0, path.length - lastPart(path).length)))];
    found = (await Promise.all(folders.map(read))).flat().filter(z => paths.includes(z.path));
  } else {
    const folder = await chooseFolder("Where are the .zip files?", "Open the folder with the files you downloaded from Google Takeout or iCloud. It's often Downloads.");
    if (!folder) return;
    found = await read(folder);
  }
  if (!found.length) throw new Error("There are no .zip files in that folder.");
  const picked = new Set(found.filter(z => z.photos).map(z => z.path));
  const chosen = await ask(close => [h("h1", {}, "Which ones should be unpacked?"),
    p("If an export came in several parts, unpack them all together. The .zip files aren't changed."),
    h("div", { className: "scroll" }, found.map(z => h("label", { className: "option" },
      h("input", { type: "checkbox", checked: picked.has(z.path), disabled: !z.photos, onchange: e => e.target.checked ? picked.add(z.path) : picked.delete(z.path) }),
      h("span", { className: "path" }, lastPart(z.path), h("small", {}, z.photos == null ? "Doesn't open. The download may not have finished." : z.photos ? `${plural(z.photos, "photo or video", "photos and videos")}, ${gigabytes(z.bytes)}` : "No photos inside"))))),
    p(`They'll go in ${target}`, "small quiet path"),
    h("div", { className: "row" }, button("Unpack", () => { if (!picked.size) throw new Error("Tick at least one."); close([...picked]); }, "main"), button("Cancel", () => close()))]);
  if (chosen) await run("unpack", { paths: chosen });
}

async function datesScreen() {
  const groups = await call("questions");
  const clock = h("div", { className: "row top" }, button("A camera's clock was wrong", () => clockScreen()));
  if (!groups.length) return [h("h1", {}, "Dates"), h("div", { className: "card good" }, h("h3", {}, "No questions left"), p("Every photo has a date.")),
    button("See the preview", () => go("preview"), "main"), clock];
  return [h("h1", {}, "When were these taken?"),
    p("The app wasn't sure about these, so it's asking. One answer covers the whole folder, unless you pick out certain photos."), groups.map(dateCard), clock];
}

// --- A camera whose clock was wrong ---

const show = (...content) => { main.replaceChildren(...content.flat(9).filter(Boolean)); main.scrollTop = 0; };

async function clockScreen() {
  drawing++;
  const { cameras, fixes } = await call("list_cameras");
  show(h("h1", {}, "Which camera had the wrong date?"),
    p("If you know when one of its photos was really taken, the app can correct the others by the same amount."),
    h("ul", { className: "list" }, cameras.map(c => h("li", {}, h("div", { className: "grow" }, h("b", {}, c.camera),
      h("div", { className: "small quiet" }, `${plural(c.count, "photo")}, dated ${c.first === c.last ? c.first : `${c.first} to ${c.last}`}`)), button("Choose", () => clockPhotos(c.camera)))),
      !cameras.length && h("li", { className: "quiet" }, "None of your photos say which camera took them.")),
    fixes.length > 0 && [h("h2", {}, "Corrections you've made"), h("ul", { className: "list" }, fixes.map(f => h("li", {}, h("div", { className: "grow" }, h("b", {}, f.camera),
      h("div", { className: "small quiet" }, `Photos dated ${f.first} to ${f.last} are now ${f.shift}`)), button("Remove", async () => { await call("remove_clock_fix", { id: f.id }); await clockScreen(); }))))],
    button("Back to dates", () => go("dates")));
}

async function clockPhotos(camera) {
  const all = await call("camera_photos", { camera });
  let picked = null, latest = 0;
  const input = h("input", { type: "text", placeholder: "14 June 2009 15:30", id: "real-date" }), meaning = h("div", { className: "card", hidden: true, role: "status" });
  const everything = h("input", { type: "checkbox", onchange: () => look() });
  const details = () => ({ camera, id: picked.id, text: input.value, everything: everything.checked });
  const save = button("Correct them", async () => {
    const done = await call("set_clock", { ...details(), save: true });
    await go("dates");
    toast(`Corrected the date of ${plural(done.count, "photo")}.`);
  }, "main");
  save.disabled = true;
  async function look() {
    const ticket = ++latest;
    save.disabled = meaning.hidden = true;
    if (!picked || !input.value.trim()) return;
    let text;
    try {
      const r = await call("set_clock", details());
      if (ticket !== latest) return;
      text = [h("b", {}, `${plural(r.count, "photo")} will be dated ${r.shift}.`), p(`${r.from} becomes ${r.to}.`),
        r.count < r.total && p(`The other ${number(r.total - r.count)} from this camera were taken over a month before or after, so they stay as they are.`, "small quiet")];
      save.disabled = false;
    } catch (e) { if (ticket !== latest) return; text = [p(e.message)]; }
    meaning.replaceChildren(...text.filter(Boolean));
    meaning.hidden = false;
  }
  input.addEventListener("input", look);
  const grid = photoGrid(all, photo => {
    picked = photo;
    grid.querySelectorAll(".photo").forEach(el => el.setAttribute("aria-pressed", el.dataset.id === String(photo.id)));
    look();
  }, x => x.taken);
  show(h("h1", {}, camera), p("Press a photo whose real date you know. A birthday or holiday is a good choice."), grid,
    h("h2", {}, h("label", { htmlFor: "real-date" }, "When was it really taken?")), input, p("Leave out the time if you don't know it.", "small quiet"),
    h("label", { className: "option" }, everything, h("span", {}, "Correct every photo from this camera", h("small", {}, "Otherwise, only the ones taken around the same time as this one."))),
    meaning, h("div", { className: "row top" }, save, button("Back", () => clockScreen())));
}

// Photos to press, a few at a time. Not redrawn when one is pressed.
function photoGrid(all, press, label = null) {
  const photos = h("div", { className: "photos" }), more = button("", () => add(), "link");
  let shown = 0;
  function add() {
    photos.append(...all.slice(shown, shown += 48).map(photo => h("button", { type: "button", className: label ? "photo long" : "photo", title: `${photo.name}\n${photo.folder || ""}`, "data-id": photo.id, "aria-pressed": "false",
      onclick: e => press(photo, e.currentTarget) }, picture(photo.id), h("span", {}, label ? label(photo) : photo.name))));
    more.hidden = shown >= all.length;
    more.textContent = `Show more (${number(Math.max(0, all.length - shown))} left)`;
  }
  add();
  return h("div", {}, photos, more);
}

// --- Clean up ---

let tab = null;
const TABS = { damaged: "Damaged", same: "Extra copies", moments: "Same moment", junk: "Not really photos", aside: "Set aside" };

async function cleanUpScreen() {
  const view = await call("clean_up"), counts = view.counts;
  if (!tab || !counts[tab]) tab = Object.keys(TABS).find(key => counts[key]) || "same";
  const top = [h("h1", {}, "Clean up"),
    p("These are only suggestions. Whatever you set aside is still copied, into a folder called “Set Aside”, so you can always change your mind."),
    h("div", { className: "tabs", role: "group", "aria-label": "Kinds of suggestions" }, Object.entries(TABS).map(([key, label]) =>
      h("button", { type: "button", "aria-pressed": String(key === tab), onclick: () => { tab = key; go().catch(e => toast(e.message)); } }, label, h("span", { className: "count" }, number(counts[key])))))];
  if (!counts[tab]) return [...top, h("div", { className: "card good" }, h("h3", {}, "Nothing here"), p("The app has no suggestions of this kind."))];
  const part = { damaged: damagedCards, same: v => groupCards(v.same, true, counts.same), moments: v => groupCards(v.moments, false, counts.moments), junk: junkCards, aside: asideCard }[tab](view);
  return [...top, part];
}

const act = (label, name, args, cls) => button(label, async () => { await call(name, args); await go(); }, cls);
const measure = x => [x.width && `${x.width} × ${x.height}`, x.size < 1e6 ? `${Math.max(1, Math.round(x.size / 1e3))} KB` : `${(x.size / 1e6).toFixed(1)} MB`].filter(Boolean).join(", ");

function damagedCards(view) {
  return [p("Look for these on old backups, memory cards or phones before you throw any away."), view.damaged.map(x => h("section", { className: "card" }, h("div", { className: "row" }, h("div", { className: "mini" }, picture(x.id)),
    h("div", { className: "grow" }, h("h3", { className: "path" }, x.name), p(x.why), p(x.folder, "small quiet path"),
      x.good ? p(`There's a good copy: ${x.good}`, "path") : p("No good copy was found in your folders."))),
    h("div", { className: "row" }, act(x.good ? "Set the damaged one aside" : "Set it aside", "set_aside", { ids: [x.id] }, x.good ? "main" : ""), act("Leave it as it is", "leave_alone", { ids: [x.id], about: "damaged" })))),
    view.counts.damaged > view.damaged.length && p("More will appear as you work through these.", "quiet")];
}

function groupCards(groups, same, total) {
  return [p(same ? "The same picture more than once: smaller, saved again, or turned. The best one is ticked." : "Several shots of the same scene, seconds apart. They're all ticked, so untick the ones you don't need."),
    same && total > 1 && h("div", { className: "row" }, button(`Keep the best of all ${number(total)}`, async () => {
      if (await confirm("Keep only the best of each?", `The app will keep the ticked one from each of the ${number(total)} groups, and set the other copies aside. You can bring any of them back.`, "Keep the best")) { await call("keep_best_copies"); await go(); }
    })),
    groups.map(group => {
      const keep = new Set((same ? group.slice(0, 1) : group).map(x => x.id));
      const save = button("", async () => { await call("keep_some", { keep: [...keep], aside: group.filter(x => !keep.has(x.id)).map(x => x.id), same }); await go(); }, "main");
      const say = () => { save.textContent = keep.size === group.length ? "Keep them all" : `Keep ${number(keep.size)}, set ${number(group.length - keep.size)} aside`; save.disabled = !keep.size; };
      say();
      return h("section", { className: "card" }, h("h3", {}, group[0].guess || "No date"), h("div", { className: "compare" }, group.map((x, i) => h("div", { className: "choice" },
        h("button", { type: "button", className: "photo", title: "See it bigger", onclick: () => bigger(x) }, picture(x.id)),
        h("label", {}, h("input", { type: "checkbox", checked: keep.has(x.id), onchange: e => { e.target.checked ? keep.add(x.id) : keep.delete(x.id); say(); } }), h("span", { className: "path" }, x.name)),
        h("div", { className: "small quiet path" }, measure(x), h("br"), lastPart(x.folder), i === 0 && [h("br"), h("b", {}, same ? "Best copy" : "Sharpest")])))),
        h("div", { className: "row" }, save, keep.size < group.length && button("Keep them all", async () => { await call("keep_some", { keep: group.map(x => x.id), aside: [] }); await go(); })));
    }), total > groups.length && p("More will appear as you work through these.", "quiet")];
}

const bigger = x => ask(close => [h("h1", { className: "path" }, x.name), h("img", { className: "big", alt: x.name, src: pictureAddress(x.id) + "&big=1" }), p(x.folder || "", "small quiet path"), button("Close", () => close(), "main")]);

function pickCard(title, photos, first, second) {
  const picked = new Set();
  const who = h("p", { className: "small quiet", role: "status" });
  const say = () => who.textContent = picked.size ? `Applies to the ${number(picked.size)} you picked.` : `Applies to ${photos.length === 1 ? "this one" : `all ${number(photos.length)}`}. Press photos to pick just some.`;
  say();
  const grid = photoGrid(photos, (x, el) => { picked.has(x.id) ? picked.delete(x.id) : picked.add(x.id); el.setAttribute("aria-pressed", String(picked.has(x.id))); say(); });
  const does = ([label, name, args]) => label && button(label, async () => { await call(name, { ids: picked.size ? [...picked] : photos.map(x => x.id), ...args }); await go(); });
  return h("section", { className: "card" }, h("h3", {}, title), grid, who, h("div", { className: "row" }, does(first), second && does(second)));
}

const junkCards = view => view.junk.map(j => pickCard(`${j.reason} (${number(j.photos.length)})`, j.photos, ["Set aside", "set_aside"], ["These are real photos", "leave_alone", { about: "junk" }]));
const asideCard = view => [p(state.copied ? "If these are already in your library, the Overview will offer to move them." : "These will be copied into the “Set Aside” folder."),
  pickCard(`Set aside (${number(view.aside.length)})`, view.aside, ["Bring back", "bring_back"])];

// Something to confirm. The photos only appear when asked for, to keep the list short.
function oddity(item) {
  if (!item.photos.length) return h("section", { className: "card" }, h("h3", {}, item.title), p(item.why));
  const card = h("section", { className: "card" }, h("h3", {}, item.title), p(item.why),
    h("div", { className: "row" }, button("That's right", async () => {
      await call("answer_dates", { ids: item.photos.map(x => x.id) });
      await go();
    }), button("See them or change the date", () => card.replaceWith(dateCard({ folder: null, photos: item.photos, title: item.title, why: item.why })))));
  return card;
}

function dateCard(group) {
  const all = group.photos, picked = new Set();
  const problems = [...new Set(all.map(x => x.problem))], guesses = [...new Set(all.map(x => x.guess).filter(Boolean))].sort();
  const input = h("input", { type: "text", placeholder: "1985, June 1985, 14 June 1985 or 1980s", "aria-label": `Date for ${group.title || lastPart(group.folder)}` });
  const meaning = h("p", { className: "small quiet", role: "status" }), who = h("p", { className: "small quiet" });
  const say = () => who.textContent = picked.size ? `Your answer will apply to the ${plural(picked.size, "photo")} you picked.` : `Your answer will apply to ${all.length === 1 ? "this photo" : `all ${number(all.length)}`}. Press a photo to answer for just that one.`;
  say();
  const answer = async text => {
    const ids = picked.size ? [...picked] : all.map(x => x.id);
    await call("answer_dates", { ids, text });
    await go();
    toast(`Saved the date for ${plural(ids.length, "photo")}.`);
  };
  const save = button("Save this date", () => answer(input.value), "main");
  save.disabled = true;
  let latest = 0;
  input.addEventListener("input", async () => {
    const ticket = ++latest;
    save.disabled = true;
    if (!input.value.trim()) { meaning.textContent = ""; return; }
    try {
      const meant = await call("read_date", { text: input.value });
      if (ticket === latest) { meaning.textContent = `Will be saved as ${meant}.`; save.disabled = false; }
    } catch (e) { if (ticket === latest) meaning.textContent = e.message; }
  });
  input.addEventListener("keydown", e => { if (e.key === "Enter" && !save.disabled) save.click(); });

  const photos = h("div", { className: "photos" });
  let shown = 0;
  const more = button("", () => showMore(), "link");
  function showMore() {
    photos.append(...all.slice(shown, shown += 24).map(photo => {
      const el = h("button", { type: "button", className: "photo", title: `${photo.name}\n${photo.problem}`, "aria-pressed": "false", onclick: () => {
        picked.has(photo.id) ? picked.delete(photo.id) : picked.add(photo.id);
        el.setAttribute("aria-pressed", picked.has(photo.id));
        say();
      } }, picture(photo.id), h("span", {}, photo.name));
      return el;
    }));
    more.hidden = shown >= all.length;
    more.textContent = `Show more (${number(all.length - Math.min(shown, all.length))} left)`;
  }
  showMore();
  const guess = guesses.length === 1 ? guesses[0] : guesses.length ? `${guesses[0]} to ${guesses.at(-1)}` : null;
  return h("section", { className: "card" }, h("h2", {}, group.title || lastPart(group.folder), " ", !group.title && h("span", { className: "quiet small" }, plural(all.length, "photo"))),
    group.folder && p(group.folder, "quiet small path"), p(group.why || problems[0]),
    problems.length > 1 && p(`…and ${plural(problems.length - 1, "similar question")}. Hover over a photo to see its own.`, "small quiet"),
    photos, more, who, h("div", { className: "row" }, h("div", { className: "grow" }, input), save, guess && button(group.why ? "That's right" : `Use the app's guess: ${guess}`, () => answer(null))), meaning);
}

// The library is part of the address because browsers remember pictures, and libraries can use the same numbers.
const pictureAddress = id => `/picture?id=${id}&t=${encodeURIComponent(token)}&library=${encodeURIComponent(state.library)}`;
function picture(id) {
  const img = h("img", { loading: "lazy", alt: "", src: pictureAddress(id) });
  img.addEventListener("error", () => img.replaceWith(h("div", { className: "none" }, "No picture")));
  return img;
}

const span = x => x.first ? (x.first === x.last ? x.first : `${x.first} to ${x.last}`) : "dates not settled";
const filing = a => a.type === "event" ? "Event, filed by its date" : a.by_year ? "Subject, inside each year" : "Subject, one folder for all years";

async function albumsScreen() {
  const { albums, others, events } = await call("list_albums");
  const picked = new Set();
  const make = button("Make an album", async () => {
    const chosen = others.filter(o => picked.has(o.path));
    const made = await albumDialog({ name: chosen[0].label, type: "event", by_year: true }, "Make an album", albums);
    if (!made) return;
    if (made.id) await call("put_in_album", { folders: [...picked], id: made.id });
    else await call("make_album", { folders: [...picked], name: made.name, type: made.type, by_year: made.by_year });
    await go();
  }, "main");
  make.disabled = true;
  return [h("h1", {}, "Albums"),
    p("An album gets its own folder. It can be an event, like a trip or a birthday, or a subject, like a car, a pet or a hobby. Everything else is filed by month."),
    state.settings.layout !== "albums" && h("div", { className: "card ask" }, p("Albums aren't being used, because Settings says to sort only by month or year.")),
    h("h2", {}, "Your albums"),
    h("ul", { className: "list" }, albums.map(a => h("li", {}, h("div", { className: "grow" }, h("b", {}, a.name),
      h("div", { className: "small" }, a.places.length ? `Goes in ${a.places.slice(0, 3).join(", ").replaceAll("/", " / ")}${a.places.length > 3 ? "…" : ""}`
        : "Waiting for its photos' dates to be settled"),
      h("div", { className: "small quiet" }, `${filing(a)}. ${[...a.folders.map(f => `${lastPart(f.path)}: ${plural(f.photos, "photo")}, ${span(f)}`), ...(a.picked ? [`${plural(a.picked, "photo")} picked by date`] : [])].join("; ")}`)),
      button("Change", async () => {
        const made = await albumDialog(a, "Change this album");
        if (made) { await call("edit_album", { id: a.id, name: made.name, type: made.type, by_year: made.by_year }); await go(); }
      }),
      button("Not an album", async () => {
        if (a.picked && !await confirm(`Remove the album ${a.name}?`, "Its photos will be sorted by month instead. You picked some of them by hand, and the app won't suggest those as an event again.", "Remove it")) return;
        await call("remove_album", { id: a.id }); await go(); }))),
      !albums.length && h("li", { className: "quiet" }, "None yet. Pick from the folders below.")),
    events.length > 0 && [h("h2", { id: "events" }, "Could these be events?"),
      p("There are far more photos than usual on these days, and they aren't in an album yet. Name the ones worth keeping together, and skip the rest."), events.map(e => eventCard(e, albums)),
      state.counts.events > events.length && p("More will appear as you work through these.", "quiet")],
    h("h2", {}, "Other folders with names"),
    others.length ? [p("Tick one, or tick several to put them in the same album.", "quiet"),
      h("ul", { className: "list" }, others.map(o => h("li", {}, h("label", { className: "row grow" },
        h("input", { type: "checkbox", onchange: e => { e.target.checked ? picked.add(o.path) : picked.delete(o.path); make.disabled = !picked.size; } }),
        h("span", { className: "grow" }, h("b", {}, o.label), h("div", { className: "small quiet path" }, `${plural(o.photos, "photo")}, ${span(o)}. ${o.path}`)))))),
      make] : p("There aren't any others.", "quiet")];
}

// A run of busy days that might be an event. Days that don't belong can be unticked.
function eventCard(event, albums) {
  const days = new Set(event.days);
  const all = () => event.days.filter(d => days.has(d)).flatMap(d => d.photos);
  const name = h("input", { type: "text", value: event.name, placeholder: "Beach trip, Sam's birthday…", "aria-label": "Name of the event" });
  const join = albums.length > 0 && h("select", { "aria-label": "New event, or an album you have", onchange: () => { name.hidden = !!join.value; draw(); } }, h("option", { value: "" }, "A new event"), albums.map(a => h("option", { value: a.id }, `Add to ${a.name}`)));
  const grid = h("div"), save = button("", async () => {
    const ids = all().map(x => x.id);
    if (join && join.value) await call("put_photos_in_album", { ids, id: Number(join.value) });
    else if (!name.value.trim()) { name.focus(); throw new Error("Give the event a name first."); }
    else await call("make_event", { ids, name: name.value });
    await go();
  }, "main");
  const draw = () => {
    save.textContent = `${join && join.value ? "Add" : "Make an album of"} ${plural(all().length, "photo")}`;
    save.disabled = !days.size;
  };
  const drawPhotos = () => { grid.replaceChildren(photoGrid(all(), bigger)); draw(); };
  drawPhotos();
  const first = event.days[0].day, last = event.days.at(-1).day;
  return h("section", { className: "card" }, h("h3", {}, first === last ? first : `${first} to ${last}`), grid,
    event.days.length > 1 && [p("Untick any days that don't belong:", "small"), h("div", { className: "days" }, event.days.map(d => h("label", {},
      h("input", { type: "checkbox", checked: true, onchange: e => { e.target.checked ? days.add(d) : days.delete(d); drawPhotos(); } }), `${d.day.replace(/ \d+$/, "")} (${number(d.photos.length)})`)))],
    h("div", { className: "row" }, h("div", { className: "grow" }, name), join && h("div", { className: "grow" }, join)),
    h("div", { className: "row" }, save, act("Not an event", "put_photos_in_album", { ids: event.days.flatMap(d => d.photos.map(x => x.id)) })));
}

function albumDialog(album, title, joinable = []) {
  return ask(close => {
    const name = h("input", { type: "text", id: "album-name", value: album.name });
    const options = [["event", true, "An event", "Filed by date, like 2009 / 2009-06-14 Lake Trip"], ["subject", true, "A subject, inside each year", "Like 2009 / Red Tractor and 2010 / Red Tractor"],
      ["subject", false, "A subject, all in one folder", "Like Subjects / Red Tractor, whatever the year"]];
    let choice = options.find(([t, y]) => t === album.type && (t === "event" || y === !!album.by_year));
    const join = joinable.length && h("select", { id: "album-join" }, h("option", { value: "" }, "A new album"), joinable.map(a => h("option", { value: a.id }, a.name)));
    const details = h("div", {}, h("h2", {}, h("label", { htmlFor: "album-name" }, "Name")), name, h("h2", {}, "What is it?"),
      options.map(o => h("label", { className: "option" }, h("input", { type: "radio", name: "kind", checked: o === choice, onchange: () => choice = o }), h("span", {}, o[2], h("small", {}, o[3])))));
    if (join) join.addEventListener("change", () => details.hidden = !!join.value);
    return [h("h1", {}, title), join && [h("h2", {}, h("label", { htmlFor: "album-join" }, "Put these in")), join], details,
      h("div", { className: "row top" }, button("Save", () => {
        if (!(join && join.value) && !name.value.trim()) throw new Error("Give the album a name.");
        close({ id: join && join.value ? Number(join.value) : null, name: name.value, type: choice[0], by_year: choice[1] });
      }, "main"), button("Cancel", () => close()))].flat(9).filter(Boolean);
  });
}

async function previewScreen() {
  const view = await call("preview");
  if (!view.count) return [h("h1", {}, "Preview"), h("div", { className: "card" }, h("h3", {}, "Nothing new to copy"),
    p(view.waiting ? `${plural(view.waiting, "file is", "files are")} waiting for a date.` : `${plural(view.already, "file is", "files are")} already in your library.`)),
    view.waiting ? button("Look at the dates", () => go("dates"), "main") : button("Check the library", () => go("check"), "main")];
  const tight = view.free < view.bytes + 5e8;
  return [h("h1", {}, "Here's how it will look"), p("Nothing has been copied yet. Press a folder to see what goes in it."),
    h("div", { className: "figures" }, figure(view.count, "files to copy"), h("div", {}, h("b", {}, gigabytes(view.bytes)), `needed, ${gigabytes(view.free)} free`),
      figure(view.duplicates, "extra copies skipped"), figure(view.waiting, "waiting for a date")),
    tight && h("div", { className: "card ask" }, h("h3", {}, "There isn't enough room"), p("Free up some space on that drive first, or start again with the library on a bigger one.")),
    h("div", { className: "row" }, h("button", { type: "button", className: "main", disabled: tight, onclick: () => run("copy").catch(e => toast(e.message)) }, `Copy ${plural(view.count, "file")}`), p("Your originals stay where they are.", "quiet small")),
    view.worthChecking.length > 0 && [h("h2", {}, "Quick checks"),
      p("These are probably fine, but you'd know better than the app. Confirm each one, change its date, or just skip them."), view.worthChecking.map(oddity)],
    h("h2", {}, "Folders"),
    view.waiting > 0 && h("div", { className: "row" }, p(`${view.waiting === 1 ? "1 photo isn't" : `${number(view.waiting)} photos aren't`} listed here, because the app needs to ask about the date first.`, "quiet"),
      button("Look at the dates", () => go("dates"))),
    h("ul", { className: "list" }, view.folders.map(f => h("li", {}, h("button", { type: "button", className: "whole path", onclick: () => folderDialog(f).catch(e => toast(e.message)) }, f.path.replaceAll("/", " / ")), h("span", { className: "quiet" }, number(f.count)))))];
}

async function folderDialog(folder) {
  const items = await call("preview_folder", { path: folder.path });
  await ask(close => [h("h1", { className: "path" }, lastPart(folder.path)), h("div", { className: "scroll" }, h("ul", { className: "list" },
    items.map(i => h("li", {}, h("div", {}, h("b", { className: "path" }, i.name), h("div", { className: "small quiet path" }, `from ${i.was}`)))))),
    folder.count > items.length && p(`Showing the first ${number(items.length)} of ${number(folder.count)}.`, "quiet"), button("Close", () => close(), "main")].filter(Boolean));
}

function checkScreen() {
  return [h("h1", {}, "Check your library"),
    p("This reads every photo in the library and compares it with your folders as they are right now. Do this before deleting any originals. It can take a while."),
    h("div", { className: "row" }, button("Check everything", () => run("check"), "main")),
    h("h2", {}, "Check a backup"), p("Pick the folder on another drive where you keep a copy of the library. The app makes sure every photo is really there and can be read."),
    h("div", { className: "row" }, button("Choose the backup folder", async () => {
      const path = await chooseFolder("Choose your backup", "Open the folder that holds your copy of the library.", state.lastBackup);
      if (path) await run("backup", { path });
    })),
    h("h2", {}, "Full report"), p("A spreadsheet of every file: where it went, where its date came from, and why anything was left out."),
    button("Save the report", async () => { toast(`Saved as ${(await call("save_report")).path}`); }),
    state.canUndo && [h("h2", {}, "Undo the last copy"), p("Removes the copies made last time. A copy is kept if its original has gone, or if you've edited it."),
      button("Undo the last copy", async () => { if (await confirm("Undo the last copy?", "The copies made last time will be removed from the library. Your originals aren't affected.", "Undo it")) await run("undo"); })]];
}

function settingsScreen() {
  const change = async (key, value) => {
    try { await call("change_settings", { settings: { [key]: value } }); state = await call("state"); drawNav();
      if (value && (key.startsWith("find_") || key === "use_ai")) toast("This starts the next time you look for new photos."); }
    catch (e) { toast(e.message); go(); }
  };
  return [h("h1", {}, "Settings"),
    h("h2", {}, h("label", { htmlFor: "theme" }, "Light or dark")),
    h("select", { id: "theme", onchange: async e => { await call("set_theme", { theme: e.target.value }); state.theme = e.target.value; applyTheme(); } },
      [["auto", "Match this computer"], ["light", "Light"], ["dark", "Dark"]].map(([v, t]) => h("option", { value: v, selected: state.theme === v }, t))),
    h("h2", {}, "Folders being organized"),
    h("ul", { className: "list" }, state.sources.map(s => h("li", {}, h("span", { className: "grow path" }, s), button("Remove", async () => {
      if (await confirm("Stop looking in this folder?", "Photos already copied from it stay in the library, and the folder itself isn't touched.", "Stop looking")) { await call("remove_source", { path: s }); await go(); }
    })))),
    button("Add a folder", async () => {
      const path = await chooseFolder("Choose a messy folder", "Open the folder that has the photos, then press “Use this folder”.");
      if (path) { await call("add_source", { path }); await run("scan"); }
    }),
    h("h2", {}, "Incoming folder"), p("Drop new photos in one folder, and the app looks there each time it opens. You choose when they're copied."),
    state.settings.incoming ? h("ul", { className: "list" }, h("li", {}, h("span", { className: "grow path" }, state.settings.incoming), button("Stop using it", async () => { await call("set_incoming"); await go(); })))
      : button("Choose an incoming folder", async () => {
        const path = await chooseFolder("Choose an incoming folder", "Pick a folder, or make a new one, outside the tidy library.");
        if (path) { await call("set_incoming", { path }); await run("scan"); }
      }),
    h("h2", {}, "Sort photos into"), layoutPicker(state.settings.layout, change),
    h("h2", {}, "Extras"), optionList(state.settings, change), p("Changes apply to photos copied from now on. If any already copied belong somewhere else, the Overview offers to move them.", "quiet small"),
    h("h2", {}, "Your libraries"), p("Each one remembers its own folders, settings, dates and albums. The app opens the last one you used."), libraryList(),
    h("div", { className: "row" }, button("Start a new library", () => { drawing++; setup(); }), button("Add one from a folder", openExisting)),
    p(`Photo Organizer ${state.version}`, "quiet small")];
}

// --- Long jobs ---

const JOBS = { scan: "Looking through your photos", copy: "Copying your photos", check: "Checking your library", undo: "Undoing the last copy",
  move: "Moving photos in your library", unpack: "Unpacking your photos", backup: "Checking your backup" };
const COPYING = ["copy", "move", "unpack"];
let lastOptions = {};

async function run(name, options = {}) {
  lastOptions = options;
  await call("start", { name, ...options });
  await watch();
}

let watching = false;
async function watch() {
  if (watching) return;
  watching = true;
  drawing++;
  try {
    nav.hidden = true;
    const bar = h("progress"), text = h("p", { className: "quiet", role: "status" });
    let drawn = false;
    for (;;) {
      const { job } = state = await call("state");
      if (!job) return void setTimeout(() => go("home"));
      if (job.finished) {
        await call("clear_job");
        state = await call("state");
        if (state.library) drawNav();
        main.replaceChildren(...result(job).flat(9).filter(Boolean));
        main.focus();
        return;
      }
      if (!drawn) {
        main.replaceChildren(h("h1", {}, JOBS[job.name]), p(COPYING.includes(job.name) ? "You can keep using your computer. Leave this window open." : "You can keep using your computer."),
          bar, text, button("Stop", async b => { await call("stop"); b.textContent = "Stopping…"; }));
        drawn = true;
      }
      if (job.total) { bar.max = job.total; bar.value = job.done; } else bar.removeAttribute("value");
      text.textContent = job.total ? `${job.message}: ${number(job.done)} of ${number(job.total)}` : job.message;
      await new Promise(r => setTimeout(r, 400));
    }
  } finally { watching = false; }
}

function problems(title, entries, note) {
  if (!entries.length) return null;
  return h("details", { className: "card" }, h("summary", {}, `${title} (${number(entries.length)})`), note && p(note, "small"),
    h("ul", { className: "small" }, entries.slice(0, 200).map(e => h("li", { className: "path" }, Array.isArray(e) ? `${e[0]}: ${e[1]}` : e))),
    entries.length > 200 && p("The full report lists the rest.", "small"));
}

function result(job) {
  const r = job.result, back = button("Back to the overview", () => go("home"));
  if (job.error) return [h("h1", {}, job.error.startsWith("Stopped.") ? "Stopped" : "That didn't work"), h("div", { className: "card ask" }, p(job.error)),
    h("div", { className: "row" }, state.library && state.sources.length > 0 && button("Try again", () => run(job.name, lastOptions), "main"), back)];
  if (job.name === "scan" || job.name === "unpack") {
    if (r.problem) return [h("h1", {}, "Finished, apart from one thing"), h("div", { className: "card ask" }, p(r.problem)), back];
    setTimeout(() => go("home").catch(e => toast(e.message)));
    return [p("Done.")];
  }
  if (job.name === "move") return [h("h1", {}, `${plural(r.moved, "photo")} moved`), problems("Left where they were", r.kept), problems("Not copied", r.failed, "Your originals are fine. Look for new photos, then copy again."), back];
  if (job.name === "backup") return [h("h1", {}, r.all_safe ? "Your backup has everything" : "Your backup is missing some files"),
    h("div", { className: "card " + (r.all_safe ? "good" : "ask") }, p(`${number(r.safe)} of ${plural(r.checked, "file")} in the library are also in the backup. Each one was read and compared.`)),
    r.same_drive && h("div", { className: "card ask" }, p("This folder is on the same drive as your library. If that drive fails, you'd lose both, so keep a copy on another drive as well.")),
    r.missing_count > 0 && [problems(`Missing or different: ${number(r.missing_count)}`, r.missing, "Copy these from your library folder to the backup, then check again.")], problems("Couldn't be read", r.unreadable), back];
  if (job.name === "copy") return [h("h1", {}, `${plural(r.copied, "file")} copied`), h("div", { className: "card good" }, p("Every copy was compared with its original as it was made.")),
    r.dates_saved > 0 && p(`A corrected date was saved inside ${plural(r.dates_saved, "photo")}.`),
    r.dates_not_saved > 0 && p(`${plural(r.dates_not_saved, "file is", "files are")} a type that can't hold a corrected date.`),
    problems("Copied, but the date couldn't be saved inside", r.dates_failed), problems("Not copied", r.failed, "Your originals are fine. Looking again and copying again often fixes this."),
    state.counts?.waiting > 0 && p(`${plural(state.counts.waiting, "photo is", "photos are")} still waiting for a date.`),
    h("div", { className: "row top" }, button("Open the library folder", () => call("show_folder"), "main"), button("Check everything", () => run("check")), back)];
  if (job.name === "undo") return [h("h1", {}, `${plural(r.removed, "copy", "copies")} removed`), p("Your originals weren't touched."), problems("Kept", r.kept), back];
  return [h("h1", {}, r.all_safe ? "Every photo and video found is in the library" : "Keep your originals for now"),
    h("div", { className: "card " + (r.all_safe ? "good" : "ask") }, p(`${number(r.safe)} of ${plural(r.found, "photo or video", "photos and videos")} are safely in the library.`),
      r.waiting > 0 && p(`${plural(r.waiting, "is", "are")} waiting for a date.`)),
    problems("Not copied yet", r.not_copied), problems("New or changed since the last look", r.new, "Look for new photos to pick these up."),
    problems("Gone from the library", r.missing, "Copying them again brings them back."),
    r.missing.length > 0 && button("Copy the missing files again", () => run("copy", { missing: true })),
    problems("Different from what was copied", r.changed, "Fine if you edited them. If you didn't, the drive may be failing."),
    problems("Couldn't be read", r.unreadable), problems("Folders that can't be found", r.sources_gone),
    problems("Left out", r.left_out, "These don't look like photos or videos. Have a look before deleting any originals."),
    h("div", { className: "row top" }, back)];
}

// --- Start ---

function applyTheme() {
  if (state.theme === "light" || state.theme === "dark") document.documentElement.dataset.theme = state.theme;
  else delete document.documentElement.dataset.theme;
}

async function start() {
  state = await call("state");
  applyTheme();
  await go("home");
}

start().catch(e => main.replaceChildren(h("h1", {}, "Photo Organizer isn't running"), p(e.message)));
setInterval(() => { if (!watching) call("state").catch(() => {}); }, 60000);  // lets the app know this page is still open
