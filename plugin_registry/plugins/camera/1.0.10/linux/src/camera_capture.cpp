#include "camera_capture.h"
#include "camera_params.h"

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <dirent.h>
#include <fcntl.h>
#include <linux/videodev2.h>
#include <sstream>
#include <thread>
#include <stdexcept>
#include <string>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/select.h>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

namespace pai::camera {
namespace {

struct Fmt {
    uint32_t pixfmt;
    uint32_t width;
    uint32_t height;
};

int xioctl(int fd, unsigned long req, void* arg) {
    int r;
    do { r = ioctl(fd, req, arg); } while (r == -1 && errno == EINTR);
    return r;
}

// Verify the node is a real capture device (skips /dev/video1 metadata nodes).
int OpenCaptureDevice(const std::string& override_path,
                      std::string& out_path,
                      std::string& err) {
    std::vector<std::string> candidates;
    if (!override_path.empty()) {
        candidates.push_back(override_path);
    } else {
        for (int i = 0; i < 20; ++i) {
            char buf[32];
            std::snprintf(buf, sizeof(buf), "/dev/video%d", i);
            candidates.emplace_back(buf);
        }
    }

    for (const auto& node : candidates) {
        int fd = ::open(node.c_str(), O_RDWR | O_NONBLOCK);
        if (fd < 0) continue;

        struct v4l2_capability cap {};
        if (xioctl(fd, VIDIOC_QUERYCAP, &cap) < 0) { ::close(fd); continue; }

        const bool is_capture =
            (cap.capabilities & V4L2_CAP_VIDEO_CAPTURE) ||
            (cap.capabilities & V4L2_CAP_VIDEO_CAPTURE_MPLANE);
        const bool can_stream = (cap.capabilities & V4L2_CAP_STREAMING) != 0;

        if (!is_capture || !can_stream) { ::close(fd); continue; }

        out_path = node;
        return fd;
    }
    err = "no usable capture device found (/dev/video0..19)";
    return -1;
}

std::string FourccName(uint32_t v) {
    char s[5] = {
        char(v & 0xff), char((v >> 8) & 0xff),
        char((v >> 16) & 0xff), char((v >> 24) & 0xff), 0
    };
    return s;
}

// Ask the driver what it supports, then negotiate in preference order.
bool NegotiateFormat(int fd, Fmt& out, std::string& err) {
    std::vector<uint32_t> supported;
    {
        struct v4l2_fmtdesc d {};
        d.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        for (d.index = 0; xioctl(fd, VIDIOC_ENUM_FMT, &d) == 0; ++d.index) {
            supported.push_back(d.pixelformat);
        }
    }
    if (supported.empty()) { err = "device reports no capture formats"; return false; }

    auto has = [&](uint32_t f) {
        return std::find(supported.begin(), supported.end(), f) != supported.end();
    };

    std::vector<uint32_t> prefs;
    if (has(V4L2_PIX_FMT_MJPEG)) prefs.push_back(V4L2_PIX_FMT_MJPEG);
    if (has(V4L2_PIX_FMT_YUYV))  prefs.push_back(V4L2_PIX_FMT_YUYV);
    if (has(V4L2_PIX_FMT_NV12))  prefs.push_back(V4L2_PIX_FMT_NV12);
    if (prefs.empty()) prefs = supported;   // fall back to whatever it advertises

    const uint32_t sizes[][2] = {
        {1280, 720}, {960, 540}, {640, 480}, {640, 360}, {320, 240}
    };

    for (uint32_t pf : prefs) {
        for (auto& sz : sizes) {
            // Fresh struct per attempt — a failed S_FMT may leave fmt undefined
            struct v4l2_format fmt {};
            fmt.type                = V4L2_BUF_TYPE_VIDEO_CAPTURE;
            fmt.fmt.pix.width       = sz[0];
            fmt.fmt.pix.height      = sz[1];
            fmt.fmt.pix.pixelformat = pf;
            fmt.fmt.pix.field       = V4L2_FIELD_NONE;

            if (xioctl(fd, VIDIOC_S_FMT, &fmt) == 0 &&
                fmt.fmt.pix.pixelformat == pf) {
                out.pixfmt = fmt.fmt.pix.pixelformat;
                out.width  = fmt.fmt.pix.width;
                out.height = fmt.fmt.pix.height;
                return true;
            }
        }
    }

    std::string avail;
    for (uint32_t f : supported) {
        if (!avail.empty()) avail += ",";
        avail += FourccName(f);
    }
    err = "VIDIOC_S_FMT failed on every preferred format; "
          "device advertises: " + avail;
    return false;
}

std::string default_output_path() {
    const char* home = std::getenv("HOME");
    std::string dir = home ? std::string(home) + "/Pictures/PAI" : "/tmp/pai";
    struct stat st {};
    if (::stat(dir.c_str(), &st) < 0) {
        if (::mkdir(dir.c_str(), 0755) < 0 && errno != EEXIST) {
            dir = "/tmp/pai";
            ::mkdir(dir.c_str(), 0755);
        }
    }
    char buf[64];
    std::time_t t = std::time(nullptr);
    std::strftime(buf, sizeof(buf), "%Y%m%d_%H%M%S", std::localtime(&t));
    return dir + "/PAI_" + buf + ".jpg";
}

// Prevent shell injection via outputPath
std::string shellQuote(const std::string& s) {
    std::string out = "'";
    for (char c : s) {
        if (c == '\'') out += "'\\''";
        else out += c;
    }
    out += "'";
    return out;
}

// Wait up to 5 s for the next frame of a streaming device and copy it out (before the buffer is re-queued).
bool GrabFrame(int fd, void* data, std::vector<char>& frame, std::string& err) {
    fd_set fds; FD_ZERO(&fds); FD_SET(fd, &fds);
    struct timeval tv { .tv_sec = 5, .tv_usec = 0 };
    int r = select(fd + 1, &fds, nullptr, nullptr, &tv);
    if (r <= 0) { err = r == 0 ? "DQBUF timeout (no frame in 5s)" : "select() failed before DQBUF"; return false; }
    struct v4l2_buffer dq {};
    dq.type   = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    dq.memory = V4L2_MEMORY_MMAP;
    if (xioctl(fd, VIDIOC_DQBUF, &dq) < 0) { err = "VIDIOC_DQBUF failed"; return false; }
    frame.assign(static_cast<const char*>(data), static_cast<const char*>(data) + dq.bytesused);
    if (xioctl(fd, VIDIOC_QBUF, &dq) < 0) { err = "VIDIOC_QBUF failed"; return false; }
    return true;
}

// One raw frame -> JPEG bytes (an MJPEG frame already is one). ffmpeg runs without the caller's text in the command.
bool ToJpeg(const std::vector<char>& frame, const Fmt& fmt, std::vector<unsigned char>& jpeg, std::string& err) {
    if (fmt.pixfmt == V4L2_PIX_FMT_MJPEG) { jpeg.assign(frame.begin(), frame.end()); return true; }
    const std::string tag = std::to_string(::getpid()) + "_" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count());
    const std::string raw = "/tmp/pai_camera_stream_" + tag + ".raw";
    const std::string out = "/tmp/pai_camera_stream_" + tag + ".jpg";
    {
        FILE* f = std::fopen(raw.c_str(), "wb");
        if (!f) { err = "cannot write a temporary frame"; return false; }
        std::fwrite(frame.data(), 1, frame.size(), f);
        std::fclose(f);
    }
    const char* pix_fmt = (fmt.pixfmt == V4L2_PIX_FMT_YUYV) ? "yuyv422" : "nv12";
    std::ostringstream cmd;
    cmd << "ffmpeg -y -loglevel error -f rawvideo -pix_fmt " << pix_fmt << " -s " << fmt.width << "x" << fmt.height
        << " -i " << shellQuote(raw) << " -frames:v 1 " << shellQuote(out);
    const int rc = std::system(cmd.str().c_str());
    std::remove(raw.c_str());
    bool ok = false;
    if (rc == 0) {
        FILE* f = std::fopen(out.c_str(), "rb");
        if (f) {
            std::vector<unsigned char> buf(1 << 16);
            jpeg.clear();
            size_t n;
            while ((n = std::fread(buf.data(), 1, buf.size(), f)) > 0) jpeg.insert(jpeg.end(), buf.begin(), buf.begin() + n);
            std::fclose(f);
            ok = !jpeg.empty();
        }
    }
    std::remove(out.c_str());
    if (!ok) err = "JPEG conversion failed";
    return ok;
}

}  // namespace

pai::plugin::Json capture(const pai::plugin::Json& params) {
    // Parameters are checked before the device is opened.
    const std::string override_device = DevicePath(params, "");
    const std::string requested = OutputPath(params);
    const std::string lens = pai::plugin::Str(params, "lens", "back");
    if (lens != "front" && lens != "back")
        throw pai::plugin::BadParameter("`lens` must be front or back");
    const std::string out = requested.empty() ? default_output_path() : requested;

    std::string device, devErr;
    int fd = OpenCaptureDevice(override_device, device, devErr);
    if (fd < 0) throw std::runtime_error(devErr);

    Fmt chosen {};
    std::string fmtErr;
    if (!NegotiateFormat(fd, chosen, fmtErr)) {
        ::close(fd);
        throw std::runtime_error(fmtErr);
    }

    struct v4l2_requestbuffers req {};
    req.count  = 1;
    req.type   = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    req.memory = V4L2_MEMORY_MMAP;
    if (xioctl(fd, VIDIOC_REQBUFS, &req) < 0 || req.count < 1) {
        ::close(fd);
        throw std::runtime_error("VIDIOC_REQBUFS failed");
    }

    struct v4l2_buffer buf {};
    buf.type   = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    buf.memory = V4L2_MEMORY_MMAP;
    buf.index  = 0;
    if (xioctl(fd, VIDIOC_QUERYBUF, &buf) < 0) {
        ::close(fd);
        throw std::runtime_error("VIDIOC_QUERYBUF failed");
    }

    void* data = mmap(nullptr, buf.length,
                      PROT_READ | PROT_WRITE, MAP_SHARED, fd, buf.m.offset);
    if (data == MAP_FAILED) { ::close(fd); throw std::runtime_error("mmap failed"); }

    if (xioctl(fd, VIDIOC_QBUF, &buf) < 0) {
        munmap(data, buf.length); ::close(fd);
        throw std::runtime_error("VIDIOC_QBUF failed");
    }

    enum v4l2_buf_type type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    if (xioctl(fd, VIDIOC_STREAMON, &type) < 0) {
        munmap(data, buf.length); ::close(fd);
        throw std::runtime_error("VIDIOC_STREAMON failed");
    }

    // Wait for a frame with a 5 s timeout so DQBUF can't hang forever.
    fd_set fds; FD_ZERO(&fds); FD_SET(fd, &fds);
    struct timeval tv { .tv_sec = 5, .tv_usec = 0 };
    int r = select(fd + 1, &fds, nullptr, nullptr, &tv);
    if (r <= 0) {
        xioctl(fd, VIDIOC_STREAMOFF, &type);
        munmap(data, buf.length); ::close(fd);
        throw std::runtime_error(
            r == 0 ? "DQBUF timeout (no frame in 5s)"
                   : "select() failed before DQBUF");
    }

    struct v4l2_buffer dq {};
    dq.type   = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    dq.memory = V4L2_MEMORY_MMAP;
    if (xioctl(fd, VIDIOC_DQBUF, &dq) < 0) {
        xioctl(fd, VIDIOC_STREAMOFF, &type);
        munmap(data, buf.length); ::close(fd);
        throw std::runtime_error("VIDIOC_DQBUF failed");
    }

    // ⭐ CRITICAL: copy the frame BEFORE munmap
    std::vector<char> frame(
        static_cast<const char*>(data),
        static_cast<const char*>(data) + dq.bytesused);

    xioctl(fd, VIDIOC_STREAMOFF, &type);
    munmap(data, buf.length);
    ::close(fd);

    const std::string raw = "/tmp/pai_camera_frame_"
                          + std::to_string(::getpid()) + ".raw";
    {
        FILE* f = std::fopen(raw.c_str(), "wb");
        if (!f) throw std::runtime_error("cannot write raw frame to " + raw);
        std::fwrite(frame.data(), 1, frame.size(), f);
        std::fclose(f);
    }

    const bool native_jpeg = (chosen.pixfmt == V4L2_PIX_FMT_MJPEG);
    int rc = 0;
    if (native_jpeg) {
        std::ostringstream cmd;
        cmd << "cp " << shellQuote(raw) << " " << shellQuote(out);
        rc = std::system(cmd.str().c_str());
    } else {
        const char* pix_fmt =
            (chosen.pixfmt == V4L2_PIX_FMT_YUYV) ? "yuyv422" : "nv12";
        std::ostringstream cmd;
        cmd << "ffmpeg -y -loglevel error -f rawvideo"
            << " -pix_fmt " << pix_fmt
            << " -s " << chosen.width << "x" << chosen.height
            << " -i " << shellQuote(raw)
            << " -frames:v 1 " << shellQuote(out);
        rc = std::system(cmd.str().c_str());
    }
    std::remove(raw.c_str());
    if (rc != 0) throw std::runtime_error(
        "JPEG conversion failed (native=" +
        std::string(native_jpeg ? "yes" : "no") + ")");

    struct stat st {};
    ::stat(out.c_str(), &st);

    return pai::plugin::Json{
        {"ok", true},
        {"path", out},
        {"device", device},
        {"size_bytes", static_cast<int64_t>(st.st_size)},
        {"width", chosen.width},
        {"height", chosen.height},
        {"pixel_format", FourccName(chosen.pixfmt)},
        // A desktop webcam has one lens: this is the lens the caller asked for (default back), not a detected one.
        {"lens", lens},
        {"mime", "image/jpeg"},
    };
}


pai::plugin::Json stream(const pai::plugin::Json& params) {
    // Everything is checked before the device is opened.
    const std::string override_device = DevicePath(params, "");
    const int64_t frames = StreamFrames(params);
    const int64_t interval_ms = StreamIntervalMs(params);

    std::string device, devErr;
    int fd = OpenCaptureDevice(override_device, device, devErr);
    if (fd < 0) throw std::runtime_error(devErr);

    Fmt chosen {};
    std::string fmtErr;
    if (!NegotiateFormat(fd, chosen, fmtErr)) { ::close(fd); throw std::runtime_error(fmtErr); }

    struct v4l2_requestbuffers req {};
    req.count  = 1;
    req.type   = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    req.memory = V4L2_MEMORY_MMAP;
    if (xioctl(fd, VIDIOC_REQBUFS, &req) < 0 || req.count < 1) { ::close(fd); throw std::runtime_error("VIDIOC_REQBUFS failed"); }

    struct v4l2_buffer buf {};
    buf.type   = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    buf.memory = V4L2_MEMORY_MMAP;
    buf.index  = 0;
    if (xioctl(fd, VIDIOC_QUERYBUF, &buf) < 0) { ::close(fd); throw std::runtime_error("VIDIOC_QUERYBUF failed"); }
    void* data = mmap(nullptr, buf.length, PROT_READ | PROT_WRITE, MAP_SHARED, fd, buf.m.offset);
    if (data == MAP_FAILED) { ::close(fd); throw std::runtime_error("mmap failed"); }
    if (xioctl(fd, VIDIOC_QBUF, &buf) < 0) { munmap(data, buf.length); ::close(fd); throw std::runtime_error("VIDIOC_QBUF failed"); }
    enum v4l2_buf_type type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    if (xioctl(fd, VIDIOC_STREAMON, &type) < 0) { munmap(data, buf.length); ::close(fd); throw std::runtime_error("VIDIOC_STREAMON failed"); }

    pai::plugin::Json list = pai::plugin::Json::array();
    std::string err;
    for (int64_t i = 0; i < frames && err.empty(); ++i) {
        if (i > 0) std::this_thread::sleep_for(std::chrono::milliseconds(interval_ms));
        std::vector<char> raw;
        std::vector<unsigned char> jpeg;
        if (!GrabFrame(fd, data, raw, err)) break;
        if (!ToJpeg(raw, chosen, jpeg, err)) break;
        const int64_t size = static_cast<int64_t>(jpeg.size());
        list.push_back({{"index", i + 1}, {"size_bytes", size},
                        {"image", pai::plugin::AttachBlob("frame_" + std::to_string(i + 1), "image/jpeg", std::move(jpeg))}});
    }
    xioctl(fd, VIDIOC_STREAMOFF, &type);
    munmap(data, buf.length);
    ::close(fd);
    if (list.empty()) throw std::runtime_error(err.empty() ? "no frame captured" : err);

    pai::plugin::Json result = {
        {"ok", true},
        {"device", device},
        {"width", chosen.width},
        {"height", chosen.height},
        {"pixelFormat", FourccName(chosen.pixfmt)},
        {"interval_ms", interval_ms},
        {"frame_count", static_cast<int64_t>(list.size())},
        {"frames", list},
    };
    if (!err.empty()) result["warning"] = "stopped early: " + err;
    return result;
}

}  // namespace pai::camera
