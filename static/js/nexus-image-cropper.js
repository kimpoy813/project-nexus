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
     server-side crop applied after the fact cannot offer.

   Options, all read from the input:
     data-nx-crop-ratio="1"     frame width / height (default 1, a square)
     data-nx-crop-size="640"    longest output edge in pixels (default 640)
     data-nx-crop-shape="circle" draw the round guide the avatar uses
     data-nx-crop-label="..."   dialog title (default "Crop the photo")

   Optional siblings the template may render for feedback:
     [data-nx-crop-preview]  an <img> that shows the chosen result
     [data-nx-crop-status]   an element whose text describes it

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

    /** Frame size for a stage of the given width, at the requested ratio. */
    function frameFor(stageWidth, ratio) {
        var width = Math.max(1, stageWidth);
        return { width: width, height: Math.max(1, Math.round(width / ratio)) };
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
            '<h2 class="nx-crop-title" id="nx-crop-title">Crop the photo</h2>' +
            '<p class="nx-crop-hint">Drag to reposition, scroll or use the slider to zoom. ' +
                'What is inside the frame is what the site shows.</p>' +
            '<div class="nx-crop-stage" data-nx-crop-stage>' +
                '<canvas data-nx-crop-canvas></canvas>' +
                '<span class="nx-crop-guide" data-nx-crop-guide aria-hidden="true"></span>' +
            '</div>' +
            '<div class="nx-crop-controls">' +
                '<label class="nx-crop-zoom">' +
                    '<span>Zoom</span>' +
                    '<input type="range" min="0" max="100" value="0" step="1" data-nx-crop-zoom>' +
                '</label>' +
                '<button type="button" class="nx-btn nx-btn--secondary nx-btn--compact" data-nx-crop-reset>Reset</button>' +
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
    var zoomSlider = null;
    var titleLabel = null;

    var session = null;   // the crop in progress
    var pendingFrame = 0; // requestAnimationFrame handle

    function startSession(input, image, url, options) {
        var frame = frameFor(stageSize(), options.ratio);
        var minScale = minScaleFor(image, frame);
        session = {
            input: input,
            image: image,
            url: url,
            options: options,
            frame: frame,
            minScale: minScale,
            scale: minScale,
            offsetX: 0,
            offsetY: 0
        };
        centre();
    }

    function stageSize() {
        // The stage is square in CSS; measure it rather than assume a size, so a
        // narrow phone screen and a wide admin screen both crop what they show.
        var width = stage.clientWidth || stage.offsetWidth || 320;
        return width;
    }

    function centre() {
        var scaledWidth = session.image.width * session.scale;
        var scaledHeight = session.image.height * session.scale;
        session.offsetX = clampOffset(0, scaledWidth, session.frame.width);
        session.offsetY = clampOffset(0, scaledHeight, session.frame.height);
    }

    function setScale(scale, anchorX, anchorY) {
        var next = Math.min(session.minScale * MAX_ZOOM, Math.max(session.minScale, scale));
        if (next === session.scale) return;

        // Zoom towards the pointer (or the middle of the frame) so the point
        // under the cursor stays put, which is what makes aiming at a face work.
        var factor = next / session.scale;
        var originX = typeof anchorX === "number" ? anchorX : session.frame.width / 2;
        var originY = typeof anchorY === "number" ? anchorY : session.frame.height / 2;
        session.offsetX = originX - (originX - session.offsetX) * factor;
        session.offsetY = originY - (originY - session.offsetY) * factor;
        session.scale = next;
        constrain();
    }

    function constrain() {
        session.offsetX = clampOffset(
            session.offsetX, session.image.width * session.scale, session.frame.width
        );
        session.offsetY = clampOffset(
            session.offsetY, session.image.height * session.scale, session.frame.height
        );
        syncSlider();
    }

    function syncSlider() {
        if (!zoomSlider) return;
        var span = session.minScale * (MAX_ZOOM - 1);
        var position = span > 0 ? (session.scale - session.minScale) / span : 0;
        zoomSlider.value = String(Math.round(position * 100));
    }

    /* ---------------------------------------------------------------- drawing */

    function sizeCanvas() {
        var ratio = window.devicePixelRatio || 1;
        canvas.style.width = session.frame.width + "px";
        canvas.style.height = session.frame.height + "px";
        canvas.width = Math.round(session.frame.width * ratio);
        canvas.height = Math.round(session.frame.height * ratio);
        stage.style.height = session.frame.height + "px";
        context.setTransform(ratio, 0, 0, ratio, 0, 0);
    }

    function draw() {
        if (!session) return;
        context.clearRect(0, 0, session.frame.width, session.frame.height);
        context.drawImage(
            session.image,
            session.offsetX, session.offsetY,
            session.image.width * session.scale, session.image.height * session.scale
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

    /* ------------------------------------------------------------------- open */

    function open(input, file) {
        var options = optionsFor(input);
        var url = window.URL && window.URL.createObjectURL ? window.URL.createObjectURL(file) : "";
        var image = new window.Image();

        image.onload = function () {
            ensureDialog(options);
            startSession(input, image, url, options);
            sizeCanvas();
            draw();
            show();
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
            zoomSlider = dialog.querySelector("[data-nx-crop-zoom]");
            titleLabel = dialog.querySelector("#nx-crop-title");
            context = canvas.getContext("2d");
            bindDialog();
        }
        titleLabel.textContent = options.label;
        guide.hidden = options.shape !== "circle";
        guide.style.borderRadius = options.shape === "circle" ? "50%" : "0";
    }

    function show() {
        session.previousFocus = document.activeElement;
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
        var focus = session && session.previousFocus;
        var input = session && session.input;
        session = null;
        if (!keepSelection && input) input.value = "";
        if (focus && focus.focus) focus.focus();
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

    function showPreview(input, blob) {
        var preview = sibling(input, "data-nx-crop-preview");
        if (!preview || !window.URL || !window.URL.createObjectURL) return;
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
            if (!session) return;
            session.scale = session.minScale;
            centre();
            constrain();
            requestDraw();
        });

        zoomSlider.addEventListener("input", function () {
            if (!session) return;
            var position = numberFrom(zoomSlider.value, 0) / 100;
            var next = session.minScale + session.minScale * (MAX_ZOOM - 1) * position;
            setScale(next);
            requestDraw();
        });

        // Escape closes without applying, matching every other dismissible
        // surface in the system, and Tab stays inside the dialog.
        dialog.addEventListener("keydown", function (event) {
            if (event.key === "Escape") {
                event.preventDefault();
                close(false);
                return;
            }
            if (event.key === "Tab") trapTab(event);
        });

        bindStage();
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

    function bindStage() {
        var dragging = false;
        var lastX = 0;
        var lastY = 0;

        stage.addEventListener("pointerdown", function (event) {
            if (!session) return;
            dragging = true;
            lastX = event.clientX;
            lastY = event.clientY;
            if (stage.setPointerCapture && event.pointerId !== undefined) {
                stage.setPointerCapture(event.pointerId);
            }
            stage.classList.add("is-dragging");
            event.preventDefault();
        });

        stage.addEventListener("pointermove", function (event) {
            if (!dragging || !session) return;
            session.offsetX += event.clientX - lastX;
            session.offsetY += event.clientY - lastY;
            lastX = event.clientX;
            lastY = event.clientY;
            constrain();
            requestDraw();
        });

        function stopDrag(event) {
            if (!dragging) return;
            dragging = false;
            stage.classList.remove("is-dragging");
            if (stage.releasePointerCapture && event && event.pointerId !== undefined) {
                stage.releasePointerCapture(event.pointerId);
            }
        }
        stage.addEventListener("pointerup", stopDrag);
        stage.addEventListener("pointercancel", stopDrag);

        stage.addEventListener("wheel", function (event) {
            if (!session) return;
            event.preventDefault();
            var bounds = stage.getBoundingClientRect();
            setScale(
                session.scale * Math.exp(-event.deltaY * 0.0015),
                event.clientX - bounds.left,
                event.clientY - bounds.top
            );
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
            sourceRect: sourceRect
        }
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", function () { enhance(document); });
    } else {
        enhance(document);
    }
})(window, document);
