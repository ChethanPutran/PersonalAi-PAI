#include "my_application.h"


#include <flutter_linux/flutter_linux.h>
#ifdef GDK_WINDOWING_X11
#include <gdk/gdkx.h>
#endif

#include "agent/bridge/plugin_channel.h"
#include "flutter/generated_plugin_registrant.h"

struct _MyApplication {
  GtkApplication parent_instance;
  char** dart_entrypoint_arguments;
};

G_DEFINE_TYPE(MyApplication, my_application, GTK_TYPE_APPLICATION)

// The GTK application id: APPLICATION_ID, or PAI_APPLICATION_ID when the launcher sets one (the dev copy of the app,
// scripts/pai_dev_desktop.sh). The id decides the single instance, the window class and where the app keeps its data
// (device id, login), so a copy with its own id runs beside the released app instead of focusing it or sharing its
// device id (ISS-0506).
static const gchar* application_id() {
  const gchar* id = g_getenv("PAI_APPLICATION_ID");
  return (id != nullptr && g_application_id_is_valid(id)) ? id : APPLICATION_ID;
}

// "PAI", or "PAI (dev)" for a copy running under its own id, so the two windows can be told apart.
static const gchar* window_title() {
  return g_strcmp0(application_id(), APPLICATION_ID) == 0 ? "PAI" : "PAI (dev)";
}

// Called when first Flutter frame received.
static void first_frame_cb(MyApplication* self, FlView* view) {
  gtk_widget_show(gtk_widget_get_toplevel(GTK_WIDGET(view)));
}

// Path of the icon bundled next to the executable (data/pai.svg), or NULL.
// Read from /proc/self/exe so it works wherever the bundle was unpacked.
static gchar* find_bundled_icon() {
  g_autofree gchar* exe = g_file_read_link("/proc/self/exe", nullptr);
  if (exe == nullptr) {
    return nullptr;
  }
  g_autofree gchar* dir = g_path_get_dirname(exe);
  gchar* icon = g_build_filename(dir, "data", "pai.svg", nullptr);
  if (!g_file_test(icon, G_FILE_TEST_EXISTS)) {
    g_free(icon);
    return nullptr;
  }
  return icon;
}

// Implements GApplication::activate.
static void my_application_activate(GApplication* application) {
  // The app was started again while it is running (a single instance, see my_application_new): show the open window.
  // A window that is still hidden is waiting for its first frame and shows itself.
  GList* windows = gtk_application_get_windows(GTK_APPLICATION(application));
  if (windows != nullptr) {
    GtkWidget* open_window = GTK_WIDGET(windows->data);
    if (gtk_widget_get_visible(open_window)) {
      gtk_window_present(GTK_WINDOW(open_window));
    }
    return;
  }

   // Flutter's Linux embedder only supports X11. Force GDK to use it
  // so we don't hit the GNOME 40+ Wayland schema crash
  // (org.gnome.settings-daemon.plugins.xsettings:antialiasing).
  gdk_set_allowed_backends("x11");
  
  MyApplication* self = MY_APPLICATION(application);
  GtkWindow* window =
      GTK_WINDOW(gtk_application_window_new(GTK_APPLICATION(application)));

  // Use a header bar when running in GNOME as this is the common style used
  // by applications and is the setup most users will be using (e.g. Ubuntu
  // desktop).
  // If running on X and not using GNOME then just use a traditional title bar
  // in case the window manager does more exotic layout, e.g. tiling.
  // If running on Wayland assume the header bar will work (may need changing
  // if future cases occur).
  gboolean use_header_bar = TRUE;
#ifdef GDK_WINDOWING_X11
  GdkScreen* screen = gtk_window_get_screen(window);
  if (GDK_IS_X11_SCREEN(screen)) {
    const gchar* wm_name = gdk_x11_screen_get_window_manager_name(screen);
    if (g_strcmp0(wm_name, "GNOME Shell") != 0) {
      use_header_bar = FALSE;
    }
  }
#endif
  g_autofree gchar* icon_path = find_bundled_icon();
  if (icon_path != nullptr) {
    gtk_window_set_icon_from_file(window, icon_path, nullptr);
  }
  if (use_header_bar) {
    GtkHeaderBar* header_bar = GTK_HEADER_BAR(gtk_header_bar_new());
    gtk_widget_show(GTK_WIDGET(header_bar));
    gtk_header_bar_set_title(header_bar, window_title());
    if (icon_path != nullptr) {
      // GNOME header bars do not draw the window icon, so show it as a widget.
      g_autoptr(GdkPixbuf) pixbuf =
          gdk_pixbuf_new_from_file_at_size(icon_path, 20, 20, nullptr);
      if (pixbuf != nullptr) {
        GtkWidget* image = gtk_image_new_from_pixbuf(pixbuf);
        gtk_widget_show(image);
        gtk_header_bar_pack_start(header_bar, image);
      }
    }
    gtk_header_bar_set_show_close_button(header_bar, TRUE);
    gtk_window_set_titlebar(window, GTK_WIDGET(header_bar));
  } else {
    gtk_window_set_title(window, window_title());
  }

  gtk_window_set_default_size(window, 1280, 720);

  g_autoptr(FlDartProject) project = fl_dart_project_new();
  fl_dart_project_set_dart_entrypoint_arguments(
      project, self->dart_entrypoint_arguments);

  FlView* view = fl_view_new(project);
  GdkRGBA background_color;
  // Background defaults to black, override it here if necessary, e.g. #00000000
  // for transparent.
  gdk_rgba_parse(&background_color, "#000000");
  fl_view_set_background_color(view, &background_color);
  gtk_widget_show(GTK_WIDGET(view));
  gtk_container_add(GTK_CONTAINER(window), GTK_WIDGET(view));

  // Show the window when Flutter renders.
  // Requires the view to be realized so we can start rendering.
  g_signal_connect_swapped(view, "first-frame", G_CALLBACK(first_frame_cb),
                           self);
  gtk_widget_realize(GTK_WIDGET(view));

  fl_register_plugins(FL_PLUGIN_REGISTRY(view));

  gtk_widget_grab_focus(GTK_WIDGET(view));

  // Setup the plugin channel for communication between Flutter and native code.
    FlEngine* engine = fl_view_get_engine(FL_VIEW(view));
  FlBinaryMessenger* messenger = fl_engine_get_binary_messenger(engine);
  
  // keep the channel alive for the lifetime of the app
  static std::unique_ptr<pai::agent::PluginChannel> g_plugin_channel;
  if (!g_plugin_channel) {
    g_plugin_channel = std::make_unique<pai::agent::PluginChannel>(messenger);
  }

}

// Implements GApplication::local_command_line.
static gboolean my_application_local_command_line(GApplication* application,
                                                  gchar*** arguments,
                                                  int* exit_status) {
  MyApplication* self = MY_APPLICATION(application);
  // Strip out the first argument as it is the binary name.
  self->dart_entrypoint_arguments = g_strdupv(*arguments + 1);

  g_autoptr(GError) error = nullptr;
  if (!g_application_register(application, nullptr, &error)) {
    g_warning("Failed to register: %s", error->message);
    *exit_status = 1;
    return TRUE;
  }

  g_application_activate(application);
  *exit_status = 0;

  return TRUE;
}

// Implements GApplication::startup.
static void my_application_startup(GApplication* application) {
  // MyApplication* self = MY_APPLICATION(object);

  // Perform any actions required at application startup.

  G_APPLICATION_CLASS(my_application_parent_class)->startup(application);
}

// Implements GApplication::shutdown.
static void my_application_shutdown(GApplication* application) {
  // MyApplication* self = MY_APPLICATION(object);

  // Perform any actions required at application shutdown.

  G_APPLICATION_CLASS(my_application_parent_class)->shutdown(application);
}

// Implements GObject::dispose.
static void my_application_dispose(GObject* object) {
  MyApplication* self = MY_APPLICATION(object);
  g_clear_pointer(&self->dart_entrypoint_arguments, g_strfreev);
  G_OBJECT_CLASS(my_application_parent_class)->dispose(object);
}

static void my_application_class_init(MyApplicationClass* klass) {
  G_APPLICATION_CLASS(klass)->activate = my_application_activate;
  G_APPLICATION_CLASS(klass)->local_command_line =
      my_application_local_command_line;
  G_APPLICATION_CLASS(klass)->startup = my_application_startup;
  G_APPLICATION_CLASS(klass)->shutdown = my_application_shutdown;
  G_OBJECT_CLASS(klass)->dispose = my_application_dispose;
}

static void my_application_init(MyApplication* self) {}

MyApplication* my_application_new() {
  // Set the program name to the application ID, which helps various systems
  // like GTK and desktop environments map this running application to its
  // corresponding .desktop file. This ensures better integration by allowing
  // the application to be recognized beyond its binary name.
  g_set_prgname(application_id());

  // No flags, so one instance per desktop session: a second start only activates the first (over the session bus; without
  // a bus it runs on its own). Two copies share one device id and would close each other's connection (ISS-0506).
  return MY_APPLICATION(g_object_new(my_application_get_type(),
                                     "application-id", application_id(), "flags",
                                     static_cast<GApplicationFlags>(0), nullptr));
}
