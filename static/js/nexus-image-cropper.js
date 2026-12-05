/* NExUS image cropper
   ────────────────────────────────────────────────────────────────────────────
   One attribute turns a plain file input into a crop-then-upload field:
   `data-nx-crop`. Choosing a picture opens the cropper, and "Use this photo"
   writes the cropped result back into *the same input*, so the form still posts
   one ordinary file and no endpoint, field name or validator changes.

   Why the crop happens in the browser rather than on the server:

   * a phone portrait is 4000x3000 and several megabytes, while the ceiling this
     project enforces is 4 MB (`accounts/upload_limits.py`) and the face in it
     occupies a few hundred pixels. Cropping and re-encoding here turns that into
     tens of kilobytes, so the upload fits the limit and arrives quickly;
   * the site shows these photos in a fixed square (the round avatar on the home
     page), so cropping to that square is what makes a team grid line up instead
     of showing six differently-framed rectangles;
   * the admin sees exactly what will be published before submitting, which a
     server-side crop applied after the fact cannot offer. The dialog repeats it
     as a live round thumbnail, because "what the site shows" for a personnel
     photo is a circle cut out of the square.

   Options, all read from the input:
     data-nx-crop-ratio="1"     frame width / height (default 1, a square)
     data-nx-crop-size="640"    longest output edge in pixels (default 640)
     data-nx-crop-quality="0.9" JPEG quality, floored at 0.5 (default 0.88)
     data-nx-crop-shape="circle" dim outside the round guide the avatar uses
     data-nx-crop-label="..."   dialog title (default "Crop the photo")

   Optional siblings the template may render for feedback:
     [data-nx-crop-preview]  an <img> that shows the chosen result
     [data-nx-crop-status]   an element whose text describes it

   Moving the photo, in every way an admin might try:
     drag            one pointer moves it, clamped so the frame never shows
                     bare canvas
     wheel / − +     zoom towards the pointer, or towards the centre
     pinch           two pointers zoom and pan together
     arrow keys      nudge 8px (Shift 32px) for the last few pixels of framing
     + − 0 keys      zoom in, zoom out, back to the opening framing
     double-click    toggles between the opening zoom and 1.6x at the pointer

   Progressive enhancement throughout: a browser that cannot decode the file,
   cannot export a canvas, or cannot write a File back into the input keeps the
   original selection and uploads it exactly as it did before this existed. The
   server normalizes whatever arrives (`accounts/image_processing.py`), so a
   cropped file and an uncropped one both end up square, right-side up and small.
   ──────────────────────────────────────────────────────────────────────────── */
(function (window, document) {
    "use strict";

    var DEFAULT_RATIO = 1;
    var DEFAULT_SIZE = 640;
    var DEFAULT_QUALITY = 0.88;
    var MIN_QUALITY = 0.5;
    var MAX_ZOOM = 4;
    var OUTPUT_FORMAT = "image/jpeg";

    /** What the −/+ buttons and the +/− keys multiply the zoom by. */
    var ZOOM_STEP = 1.25;
    /** Double-click jumps here (as a multiple of the opening zoom) and back. */
    var DOUBLE_CLICK_ZOOM = 1.6;
    /** Arrow-key nudge, in stage pixels; Shift multiplies it. */
    var NUDGE_STEP = 8;
    var NUDGE_SHIFT_MULTIPLIER = 4;
    /** Backing-store edge of the live round thumbnail (CSS size is in the sheet). */
    var THUMB_EDGE = 128;
    /** Used only when the stage cannot be measured at all. */
    var FALLBACK_STAGE_WIDTH = 320;

    /* -------------------------------------------------------------- geometry
       Pure functions, kept apart from the DOM so the maths is testable on its
       own (tests/nexus-image-cropper.test.cjs) and so a redraw can never drift
       from what the export crops. */

    /** Smallest scale at which the image still covers the whole frame. */
    function minScaleFor(image, frame) {
        var width = image && image.width ? image.width : 0;
        var height = image && image.height ? image.height : 0;
        if (!width || !height) return 1;
        return Math.max(frame.width / width, frame.height / height);
    }

    /** Keep the image over the frame: an offset may never expose bare canvas. */
    function clampOffset(offset, imageSpan, frameSpan) {
        var lowest = frameSpan - imageSpan;
        if (lowest > 0) return lowest / 2;  // smaller than the frame: centre it
        return Math.min(0, Math.max(lowest, offset));
    }

    /**
     * Output pixel size. Never larger than the source can supply at the frame's
     * minimum scale, so a small photo is not upscaled into a blur.
     */
    function outputSize(frame, minScale, maxSize) {
        var available = minScale > 0 ? frame.width / minScale : frame.width;
        var width = Math.max(1, Math.round(Math.min(maxSize, available)));
        var height = Math.max(1, Math.round(width * frame.height / frame.width));
        return { width: width, height: height };
    }

    /** The part of the image the frame is looking at, in image pixels. */
    function sourceRect(state) {
        var scale = state.scale || 1;
        return {
            x: -state.offsetX / scale,
            y: -state.offsetY / scale,
            width: state.frame.width / scale,
            height: state.frame.height / scale
        };
    }

    /**
     * Frame size for a stage of the given width, at the requested ratio.
     *
     * The width is rounded to a whole pixel on purpose: `clientWidth` can be
     * fractional, and a 439.6px frame would export 640x641 — a rectangle the
     * round avatar then has to be cut out of.
     */
    function frameFor(stageWidth, ratio) {
        var width = Math.max(1, Math.round(stageWidth || 0) || 1);
        return { width: width, height: Math.max(1, Math.round(width / ratio)) };
    }

    /**
     * The same framing at a new stage width, for a resized or rotated window.
     *
     * Every length in the session is in stage pixels, so all of them — including
     * the minimum scale, which is a ratio of two of them — scale by the same
     * factor. The photo stays exactly where the admin left it.
     */
    function refitFrame(state, stageWidth) {
        var ratio = state.frame.height ? state.frame.width / state.frame.height : DEFAULT_RATIO;
        var frame = frameFor(stageWidth, ratio);
        var factor = state.frame.width ? frame.width / state.frame.width : 1;
        return {
            frame: frame,
            minScale: state.minScale * factor,
            scale: state.scale * factor,
            offsetX: state.offsetX * factor,
            offsetY: state.offsetY * factor
        };
    }

    /** Zoom -> slider position (0-100). Linear in scale, like the slider feels. */
    function sliderFromScale(scale, minScale) {
        var span = minScale * (MAX_ZOOM - 1);
        if (!(span > 0)) return 0;
        return Math.round(((scale - minScale) / span) * 100);
    }

    /** Slider position (0-100) -> zoom. The inverse of `sliderFromScale`. */
    function scaleFromSlider(position, minScale) {
        return minScale + minScale * (MAX_ZOOM - 1) * (position / 100);
    }

    /** Distance between two pointers, for the pinch. */
    function pointerDistance(first, second) {
        var dx = second.x - first.x;
        var dy = second.y - first.y;
        return Math.sqrt(dx * dx + dy * dy);
    }

    function numberFrom(value, fallback) {
        var parsed = parseFloat(value);
        return isFinite(parsed) && parsed > 0 ? parsed : fallback;
    }

    function optionsFor(input) {
        var ratio = numberFrom(input.getAttribute("data-nx-crop-ratio"), DEFAULT_RATIO);
        return {
            ratio: ratio,
            size: Math.round(numberFrom(input.getAttribute("data-nx-crop-size"), DEFAULT_SIZE)),
            quality: Math.min(1, Math.max(MIN_QUALITY, numberFrom(
                input.getAttribute("data-nx-crop-quality"), DEFAULT_QUALITY
            ))),
            shape: (input.getAttribute("data-nx-crop-shape") || "").toLowerCase(),
            label: input.getAttribute("data-nx-crop-label") || "Crop the photo"
        };
    }

    /** `family.jpg` -> `family.jpg` cropped, `photo.heic` -> `photo.jpg`. */
    function outputName(originalName) {
        var name = String(originalName || "photo").replace(/[\\/:*?"<>|]/g, "-");
        var dot = name.lastIndexOf(".");
        var stem = dot > 0 ? name.slice(0, dot) : name;
        return stem + ".jpg";
    }

    /* ------------------------------------------------------------------ shell
       One dialog is built and reused: several personnel rows can be edited on
       the same screen, and a second overlay would only compete with the first. */

    var SHELL = '' +
        '<div class="nx-crop-backdrop" data-nx-crop-close></div>' +
        '<div class="nx-crop-panel" role="dialog" aria-modal="true" aria-labelledby="nx-crop-title">' +
            '<div class="nx-crop-head">' +
                '<div class="nx-crop-heading">' +
                    '<h2 class="nx-crop-title" id="nx-crop-title">Crop the photo</h2>' +
                    '<p class="nx-crop-hint">Drag the photo into the circle. Scroll, pinch or use ' +
                        '<span class="nx-crop-key">−</span><span class="nx-crop-key">+</span> to zoom ' +
                        'and the arrow keys to nudge it. What is inside the circle is what the site shows.</p>' +
                '</div>' +
                '<span class="nx-crop-result" data-nx-crop-result title="How the photo will look on the site">' +
                    '<canvas data-nx-crop-thumb></canvas>' +
                '</span>' +
            '</div>' +
            '<div class="nx-crop-stage" data-nx-crop-stage tabindex="0" role="group" ' +
                'aria-label="Crop frame: drag to reposition, arrow keys to nudge">' +
                '<canvas data-nx-crop-canvas></canvas>' +
                '<span class="nx-crop-guide" data-nx-crop-guide aria-hidden="true"></span>' +
            '</div>' +
            '<div class="nx-crop-controls">' +
                '<button type="button" class="nx-btn nx-btn--secondary nx-btn--step" ' +
                    'data-nx-crop-zoom-out aria-label="Zoom out">−</button>' +
                '<label class="nx-crop-zoom">' +
                    '<span class="nx-crop-zoom-label">Zoom</span>' +
                    '<input type="range" min="0" max="100" value="0" step="1" data-nx-crop-zoom>' +
                '</label>' +
                '<button type="button" class="nx-btn nx-btn--secondary nx-btn--step" ' +
                    'data-nx-crop-zoom-in aria-label="Zoom in">+</button>' +
                '<button type="button" class="nx-btn nx-btn--secondary nx-btn--compact" data-nx-crop-reset>' +
                    'Reset</button>' +
            '</div>' +
            '<div class="nx-crop-actions">' +
                '<button type="button" class="nx-btn nx-btn--secondary" data-nx-crop-close>Cancel</button>' +
                '<button type="button" class="nx-btn nx-btn--primary" data-nx-crop-apply>Use this photo</button>' +
            '</div>' +
        '</div>';

    function buildDialog() {
        var dialog = document.createElement("div");
        dialog.className = "nx-crop-dialog";
        dialog.hidden = true;
        dialog.innerHTML = SHELL;
        document.body.appendChild(dialog);
        return dialog;
    }

    /* ----------------------------------------------------------------- state */

    var dialog = null;
    var stage = null;
    var canvas = null;
    var context = null;
    var guide = null;
    var result = null;
    var thumb = null;
    var thumbContext = null;
    var zoomSlider = null;
    var zoomIn = null;
    var zoomOut = null;
    var titleLabel = null;

    var session = null;       // the crop in progress
    var previousFocus = null; // where focus returns on close
    var pendingFrame = 0;     // requestAnimationFrame claim

    function startSession(input, image, url, options) {
        var frame = frameFor(measureStage(), options.ratio);
        session = {
            input: input,
            image: image,
            url: url,
            options: options,
            frame: frame,
            minScale: minScaleFor(image, frame),
            scale: 0,
            offsetX: 0,
            offsetY: 0
        };
        session.scale = session.minScale;
        centre();
    }

    /**
     * How wide the stage really is.
     *
     * This is only honest once the dialog is on screen: a `display: none`
     * ancestor makes every measurement zero, and a zero falls back to a fixed
     * width that then disagrees with the stage the CSS laid out — which is how
     * the frame came to be a rectangle with an oval guide inside it. `open()`
     * shows the dialog first and measures second.
     */
    function measureStage() {
        var width = stage.clientWidth || stage.offsetWidth || 0;
        return width > 0 ? width : FALLBACK_STAGE_WIDTH;
    }

    function centre() {
        session.offsetX = clampOffset(0, session.image.width * session.scale, session.frame.width);
        session.offsetY = clampOffset(0, session.image.height * session.scale, session.frame.height);
    }

    function setScale(scale, anchorX, anchorY) {
        var next = Math.min(session.minScale * MAX_ZOOM, Math.max(session.minScale, scale));
        if (next === session.scale) return false;

        // Zoom towards the pointer (or the middle of the frame) so the point
        // under the cursor stays put, which is what makes aiming at a face work.
        var factor = next / session.scale;
        var originX = typeof anchorX === "number" ? anchorX : session.frame.width / 2;
        var originY = typeof anchorY === "number" ? anchorY : session.frame.height / 2;
        session.offsetX = originX - (originX - session.offsetX) * factor;
        session.offsetY = originY - (originY - session.offsetY) * factor;
        session.scale = next;
        constrain();
        return true;
    }

    function constrain() {
        session.offsetX = clampOffset(
            session.offsetX, session.image.width * session.scale, session.frame.width
        );
        session.offsetY = clampOffset(
            session.offsetY, session.image.height * session.scale, session.frame.height
        );
        syncControls();
    }

    function syncControls() {
        if (zoomSlider) zoomSlider.value = String(sliderFromScale(session.scale, session.minScale));
        if (zoomOut) zoomOut.disabled = session.scale <= session.minScale;
        if (zoomIn) zoomIn.disabled = session.scale >= session.minScale * MAX_ZOOM;
    }

    /** Back to the framing the photo arrived with. */
    function resetFraming() {
        session.scale = session.minScale;
        centre();
        constrain();
        requestDraw();
    }

    /* ---------------------------------------------------------------- drawing */

    function sizeCanvas() {
        var ratio = window.devicePixelRatio || 1;
        // The canvas fills the stage (CSS) and is sampled at the screen's own
        // resolution (attributes), so what is on screen is what gets exported.
        canvas.width = Math.max(1, Math.round(session.frame.width * ratio));
        canvas.height = Math.max(1, Math.round(session.frame.height * ratio));
        context.setTransform(ratio, 0, 0, ratio, 0, 0);

        if (thumb) {
            thumb.width = THUMB_EDGE;
            thumb.height = Math.max(1, Math.round(THUMB_EDGE * session.frame.height / session.frame.width));
        }
        // `aspect-ratio` in the stylesheet keeps the stage square; only browsers
        // without it need the height spelled out.
        if (!supportsAspectRatio()) stage.style.height = session.frame.height + "px";
    }

    function supportsAspectRatio() {
        return Boolean(window.CSS && window.CSS.supports && window.CSS.supports("aspect-ratio", "1"));
    }

    function draw() {
        if (!session) return;
        context.clearRect(0, 0, session.frame.width, session.frame.height);
        context.drawImage(
            session.image,
            session.offsetX, session.offsetY,
            session.image.width * session.scale, session.image.height * session.scale
        );
        drawThumb();
    }

    /** The same crop at thumbnail size, so the round avatar is visible while framing. */
    function drawThumb() {
        if (!thumbContext || !session) return;
        var source = sourceRect(session);
        thumbContext.clearRect(0, 0, thumb.width, thumb.height);
        thumbContext.imageSmoothingEnabled = true;
        thumbContext.imageSmoothingQuality = "high";
        thumbContext.drawImage(
            session.image,
            source.x, source.y, source.width, source.height,
            0, 0, thumb.width, thumb.height
        );
    }

    /** One redraw per frame, however many drags arrive in between. */
    function requestDraw() {
        if (pendingFrame || !session) return;
        var raf = window.requestAnimationFrame;
        if (typeof raf !== "function") { draw(); return; }
        // Claimed before the callback runs, so a synchronous polyfill (or a
        // test harness) cannot leave the flag set and freeze the redraws.
        pendingFrame = 1;
        raf(function () {
            pendingFrame = 0;
            draw();
        });
    }

    /**
     * Follow the window: a rotated phone or a resized browser changes the stage,
     * and the crop has to keep both its framing and its square.
     */
    function refit() {
        if (!session || !dialog || dialog.hidden) return;
        var width = measureStage();
        if (!width || Math.round(width) === session.frame.width) return;
        var next = refitFrame(session, width);
        session.frame = next.frame;
        session.minScale = next.minScale;
        session.scale = next.scale;
        session.offsetX = next.offsetX;
        session.offsetY = next.offsetY;
        sizeCanvas();
        constrain();
        draw();
    }

    /* ------------------------------------------------------------------- open */

    function open(input, file) {
        var options = optionsFor(input);
        var url = window.URL && window.URL.createObjectURL ? window.URL.createObjectURL(file) : "";
        var image = new window.Image();

        image.onload = function () {
            ensureDialog(options);
            // Shown before it is measured: see `measureStage()`.
            show();
            startSession(input, image, url, options);
            sizeCanvas();
            syncControls();
            draw();
        };
        image.onerror = function () {
            // Undecodable or not an image at all: leave the file where it was so
            // the server's own validation is what the admin hears about.
            release(url);
            setStatus(input, "That file could not be read as an image, so it was left unchanged.");
        };
        image.src = url;
        if (!url) image.onerror();
    }

    function ensureDialog(options) {
        if (!dialog) {
            dialog = buildDialog();
            stage = dialog.querySelector("[data-nx-crop-stage]");
            canvas = dialog.querySelector("[data-nx-crop-canvas]");
            guide = dialog.querySelector("[data-nx-crop-guide]");
            result = dialog.querySelector("[data-nx-crop-result]");
            thumb = dialog.querySelector("[data-nx-crop-thumb]");
            zoomSlider = dialog.querySelector("[data-nx-crop-zoom]");
            zoomIn = dialog.querySelector("[data-nx-crop-zoom-in]");
            zoomOut = dialog.querySelector("[data-nx-crop-zoom-out]");
            titleLabel = dialog.querySelector("#nx-crop-title");
            context = canvas.getContext("2d");
            thumbContext = thumb ? thumb.getContext("2d") : null;
            bindDialog();
            if (window.addEventListener) window.addEventListener("resize", refit);
        }
        titleLabel.textContent = options.label;

        var circle = options.shape === "circle";
        guide.hidden = !circle;
        // The thumbnail is the site's own shape: a round avatar, a square photo.
        if (result) {
            result.classList[circle ? "add" : "remove"]("is-circle");
            result.hidden = false;
        }
        if (stage.style) stage.style.aspectRatio = String(options.ratio);
    }

    function show() {
        previousFocus = document.activeElement;
        dialog.hidden = false;
        document.documentElement.classList.add("nx-crop-open");
        var apply = dialog.querySelector("[data-nx-crop-apply]");
        if (apply && apply.focus) apply.focus();
    }

    function close(keepSelection) {
        if (!dialog || dialog.hidden) return;
        dialog.hidden = true;
        document.documentElement.classList.remove("nx-crop-open");
        release(session && session.url);
        var input = session && session.input;
        session = null;
        if (!keepSelection && input) input.value = "";
        if (previousFocus && previousFocus.focus) previousFocus.focus();
        previousFocus = null;
    }

    function release(url) {
        if (url && window.URL && window.URL.revokeObjectURL) window.URL.revokeObjectURL(url);
    }

    /* ------------------------------------------------------------------ apply */

    function apply() {
        if (!session) return;
        var size = outputSize(session.frame, session.minScale, session.options.size);
        var source = sourceRect(session);
        var output = document.createElement("canvas");
        output.width = size.width;
        output.height = size.height;

        var target = output.getContext("2d");
        if (!target) { close(true); return; }
        // A crop is a resize, so let the browser average the pixels it drops
        // rather than sampling one per output pixel.
        target.imageSmoothingEnabled = true;
        target.imageSmoothingQuality = "high";
        target.drawImage(
            session.image,
            source.x, source.y, source.width, source.height,
            0, 0, size.width, size.height
        );

        var input = session.input;
        var name = outputName(input.files && input.files[0] ? input.files[0].name : "photo");
        if (typeof output.toBlob !== "function") { close(true); return; }

        output.toBlob(function (blob) {
            if (!blob) { close(true); return; }
            commit(input, blob, name, size);
        }, OUTPUT_FORMAT, session.options.quality);
    }

    /** Put the cropped bytes back into the input the form already submits. */
    function commit(input, blob, name, size) {
        var file = makeFile(blob, name);
        if (!file || !assignFiles(input, file)) {
            // No File constructor or no writable input.files: the original
            // selection stays, and the upload proceeds uncropped.
            close(true);
            setStatus(input, "This browser could not replace the file, so the original photo will be uploaded.");
            return;
        }
        showPreview(input, blob);
        setStatus(input, "Cropped to " + size.width + "×" + size.height + " · " + describeSize(blob.size) +
            ". It replaces the photo when you save.");
        close(true);
    }

    function makeFile(blob, name) {
        if (typeof window.File !== "function") return null;
        try {
            return new window.File([blob], name, { type: OUTPUT_FORMAT, lastModified: Date.now() });
        } catch (error) {
            return null;
        }
    }

    function assignFiles(input, file) {
        if (typeof window.DataTransfer !== "function") return false;
        try {
            var transfer = new window.DataTransfer();
            transfer.items.add(file);
            input.files = transfer.files;
        } catch (error) {
            return false;
        }
        return Boolean(input.files && input.files.length === 1 && input.files[0] === file);
    }

    function describeSize(bytes) {
        if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + " MB";
        return Math.max(1, Math.round(bytes / 1024)) + " KB";
    }

    /* --------------------------------------------------------------- feedback */

    function sibling(input, attribute) {
        var scope = input.closest ? input.closest("[data-nx-crop-field]") : null;
        if (scope) return scope.querySelector("[" + attribute + "]");
        var parent = input.parentNode;
        return parent ? parent.querySelector("[" + attribute + "]") : null;
    }

    /* The preview node is made here rather than sitting in the templates: an
       <img> with no source is a broken-image glyph in some browsers and an empty
       node in the accessibility tree in all of them, and until somebody has
       cropped a photo there is nothing for it to show. */
    function previewFor(input) {
        var preview = sibling(input, "data-nx-crop-preview");
        if (preview) return preview;
        var scope =
            (input.closest && input.closest("[data-nx-crop-field]")) || input.parentNode;
        if (!scope || !document.createElement) return null;
        preview = document.createElement("img");
        preview.className = "nx-crop-preview";
        preview.setAttribute("data-nx-crop-preview", "");
        preview.alt =
            input.getAttribute("data-nx-crop-preview-alt") ||
            "The photo as it will appear on the site";
        preview.hidden = true;
        if (input.nextSibling) scope.insertBefore(preview, input.nextSibling);
        else scope.appendChild(preview);
        return preview;
    }

    function showPreview(input, blob) {
        if (!window.URL || !window.URL.createObjectURL) return;
        var preview = previewFor(input);
        if (!preview) return;
        if (preview.dataset && preview.dataset.nxObjectUrl) {
            window.URL.revokeObjectURL(preview.dataset.nxObjectUrl);
        }
        var url = window.URL.createObjectURL(blob);
        preview.src = url;
        if (preview.dataset) preview.dataset.nxObjectUrl = url;
        preview.hidden = false;
    }

    function setStatus(input, text) {
        var status = sibling(input, "data-nx-crop-status");
        if (status) status.textContent = text;
    }

    /* ----------------------------------------------------------------- events */

    function bindDialog() {
        Array.prototype.forEach.call(
            dialog.querySelectorAll("[data-nx-crop-close]"),
            function (element) {
                element.addEventListener("click", function () { close(false); });
            }
        );
        dialog.querySelector("[data-nx-crop-apply]").addEventListener("click", apply);
        dialog.querySelector("[data-nx-crop-reset]").addEventListener("click", function () {
            if (session) resetFraming();
        });

        zoomIn.addEventListener("click", function () { stepZoom(ZOOM_STEP); });
        zoomOut.addEventListener("click", function () { stepZoom(1 / ZOOM_STEP); });

        zoomSlider.addEventListener("input", function () {
            if (!session) return;
            setScale(scaleFromSlider(numberFrom(zoomSlider.value, 0), session.minScale));
            requestDraw();
        });

        // Escape closes without applying, matching every other dismissible
        // surface in the system; Tab stays inside the dialog; the arrows and
        // +/− belong to the photo.
        dialog.addEventListener("keydown", function (event) {
            if (event.key === "Escape") {
                event.preventDefault();
                close(false);
                return;
            }
            if (event.key === "Tab") { trapTab(event); return; }
            handleFramingKey(event);
        });

        bindStage();
    }

    /** Zoom by a step, from the buttons or the +/− keys, about the frame centre. */
    function stepZoom(factor) {
        if (!session) return;
        setScale(session.scale * factor);
        requestDraw();
    }

    function handleFramingKey(event) {
        if (!session) return;
        // The slider owns its own arrows: let the browser move it, and its input
        // event drives the zoom.
        if (event.target === zoomSlider) return;

        var key = event.key;
        var step = NUDGE_STEP * (event.shiftKey ? NUDGE_SHIFT_MULTIPLIER : 1);
        var moved = true;

        if (key === "ArrowLeft") session.offsetX -= step;
        else if (key === "ArrowRight") session.offsetX += step;
        else if (key === "ArrowUp") session.offsetY -= step;
        else if (key === "ArrowDown") session.offsetY += step;
        else if (key === "+" || key === "=") setScale(session.scale * ZOOM_STEP);
        else if (key === "-" || key === "_") setScale(session.scale / ZOOM_STEP);
        else if (key === "0") resetFraming();
        else moved = false;

        if (!moved) return;
        event.preventDefault();
        constrain();
        requestDraw();
    }

    function trapTab(event) {
        var focusable = dialog.querySelectorAll("button, input, [tabindex]:not([tabindex='-1'])");
        if (!focusable.length) return;
        var first = focusable[0];
        var last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
        }
    }

    /* The stage: one pointer drags, two pinch, a wheel or a double-click zooms. */
    function bindStage() {
        var pointers = [];      // [{ id, x, y }] currently on the stage
        var pinch = null;       // { distance, scale, midX, midY }
        var lastTap = 0;

        function track(event) {
            for (var index = 0; index < pointers.length; index += 1) {
                if (pointers[index].id === event.pointerId) {
                    pointers[index].x = event.clientX;
                    pointers[index].y = event.clientY;
                    return pointers[index];
                }
            }
            var pointer = { id: event.pointerId, x: event.clientX, y: event.clientY };
            pointers.push(pointer);
            return pointer;
        }

        function forget(event) {
            pointers = pointers.filter(function (pointer) { return pointer.id !== event.pointerId; });
            if (pointers.length < 2) pinch = null;
            if (!pointers.length) stage.classList.remove("is-dragging");
            if (stage.releasePointerCapture && event.pointerId !== undefined) {
                try { stage.releasePointerCapture(event.pointerId); } catch (error) { /* already gone */ }
            }
        }

        function midpoint() {
            return {
                x: (pointers[0].x + pointers[1].x) / 2,
                y: (pointers[0].y + pointers[1].y) / 2
            };
        }

        /** Stage-relative coordinates, which is what the offsets are measured in. */
        function local(event) {
            var bounds = stage.getBoundingClientRect();
            return { x: event.clientX - bounds.left, y: event.clientY - bounds.top };
        }

        stage.addEventListener("pointerdown", function (event) {
            if (!session) return;
            track(event);
            if (stage.setPointerCapture && event.pointerId !== undefined) {
                try { stage.setPointerCapture(event.pointerId); } catch (error) { /* not supported */ }
            }
            if (pointers.length === 2) {
                var mid = midpoint();
                pinch = {
                    distance: pointerDistance(pointers[0], pointers[1]),
                    scale: session.scale,
                    midX: mid.x,
                    midY: mid.y
                };
            } else {
                stage.classList.add("is-dragging");
            }
            event.preventDefault();
            // Focusing the stage makes the arrow keys work from the first drag,
            // without the browser scrolling the panel to "reveal" it.
            if (stage.focus) stage.focus({ preventScroll: true });
        });

        stage.addEventListener("pointermove", function (event) {
            if (!session || !pointers.length) return;
            var pointer = null;
            for (var index = 0; index < pointers.length; index += 1) {
                if (pointers[index].id === event.pointerId) pointer = pointers[index];
            }
            if (!pointer) return;

            var previousX = pointer.x;
            var previousY = pointer.y;
            pointer.x = event.clientX;
            pointer.y = event.clientY;

            if (pointers.length >= 2 && pinch) {
                // Two fingers: zoom by how far apart they moved, and follow the
                // pair's centre so a pinch also repositions.
                var distance = pointerDistance(pointers[0], pointers[1]);
                var mid = midpoint();
                var bounds = stage.getBoundingClientRect();
                if (pinch.distance > 0) {
                    setScale(pinch.scale * (distance / pinch.distance), mid.x - bounds.left, mid.y - bounds.top);
                }
                session.offsetX += mid.x - pinch.midX;
                session.offsetY += mid.y - pinch.midY;
                pinch.midX = mid.x;
                pinch.midY = mid.y;
            } else {
                session.offsetX += event.clientX - previousX;
                session.offsetY += event.clientY - previousY;
            }
            constrain();
            requestDraw();
        });

        stage.addEventListener("pointerup", function (event) {
            // A quick second tap on the same spot zooms, the way a map does.
            if (pointers.length === 1 && session) {
                var now = Date.now();
                if (now - lastTap < 350) {
                    var at = local(event);
                    var target = session.scale > session.minScale * 1.05
                        ? session.minScale
                        : session.minScale * DOUBLE_CLICK_ZOOM;
                    setScale(target, at.x, at.y);
                    requestDraw();
                    lastTap = 0;
                    forget(event);
                    return;
                }
                lastTap = now;
            }
            forget(event);
        });
        stage.addEventListener("pointercancel", forget);
        stage.addEventListener("pointerleave", function (event) {
            // Only gives up a pointer that is really gone; capture keeps the drag
            // alive while the cursor is outside the stage.
            if (!stage.hasPointerCapture || !stage.hasPointerCapture(event.pointerId)) forget(event);
        });

        stage.addEventListener("wheel", function (event) {
            if (!session) return;
            event.preventDefault();
            var at = local(event);
            setScale(session.scale * Math.exp(-event.deltaY * 0.0015), at.x, at.y);
            requestDraw();
        }, { passive: false });
    }

    /* ------------------------------------------------------------ enhancement */

    function attach(input) {
        if (!input || input.dataset.nxCropBound === "1") return;
        input.dataset.nxCropBound = "1";
        input.addEventListener("change", function () {
            var file = input.files && input.files[0];
            if (!file) return;
            if (!file.type || file.type.indexOf("image/") !== 0) {
                setStatus(input, "That file is not an image, so it was left as it was.");
                return;
            }
            if (!supportsCropping()) {
                setStatus(input, "This browser cannot crop, so the photo will be uploaded as it is.");
                return;
            }
            open(input, file);
        });
    }

    function supportsCropping() {
        var probe = document.createElement("canvas");
        return Boolean(
            window.DataTransfer && window.File && probe.getContext &&
            typeof probe.toBlob === "function" &&
            window.URL && window.URL.createObjectURL
        );
    }

    function enhance(root) {
        root = root || document;
        if (!root.querySelectorAll) return;
        Array.prototype.forEach.call(root.querySelectorAll("input[data-nx-crop]"), attach);
    }

    window.nexusImageCropper = {
        enhance: enhance,
        attach: attach,
        geometry: {
            clampOffset: clampOffset,
            frameFor: frameFor,
            minScaleFor: minScaleFor,
            outputName: outputName,
            outputSize: outputSize,
            pointerDistance: pointerDistance,
            refitFrame: refitFrame,
            scaleFromSlider: scaleFromSlider,
            sliderFromScale: sliderFromScale,
            sourceRect: sourceRect
        }
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", function () { enhance(document); });
    } else {
        enhance(document);
    }
})(window, document);
