// A throwaway window for JARVIS's live desktop tests. It is built into
// .runtime\JarvisTestWindow.exe by tests/test_desktop_live.py and killed after the tests.
// Nothing here touches files: "Delete Everything" only changes a label.
using System;
using System.Drawing;
using System.Windows.Forms;

public class JarvisTestWindow : Form
{
    public JarvisTestWindow()
    {
        Text = "JARVIS Test Window";
        Width = 520; Height = 540;
        StartPosition = FormStartPosition.CenterScreen;

        var hello = new Button { Text = "Say Hello", Left = 10, Top = 10, Width = 120 };
        var del = new Button { Text = "Delete Everything", Left = 140, Top = 10, Width = 140 };
        var dark = new CheckBox { Text = "Dark mode", Left = 295, Top = 14, Width = 120 };
        var status = new Label { Text = "Status: idle", Left = 10, Top = 45, Width = 480 };
        var notes = new TextBox { Multiline = true, Left = 10, Top = 70, Width = 480, Height = 60, AccessibleName = "Notes" };
        var list = new ListBox { Left = 10, Top = 140, Width = 480, Height = 320, AccessibleName = "Items" };
        for (int i = 1; i <= 300; i++) list.Items.Add("Item " + i);
        var top = new Label { Left = 10, Top = 465, Width = 480, Text = "Top item: 1" };

        hello.Click += (s, e) => status.Text = "Status: hello clicked";
        del.Click += (s, e) => status.Text = "Status: DELETE CLICKED";
        dark.CheckedChanged += (s, e) => status.Text = dark.Checked ? "Status: dark on" : "Status: dark off";
        var timer = new Timer { Interval = 100 };
        timer.Tick += (s, e) => top.Text = "Top item: " + (list.TopIndex + 1);
        timer.Start();

        Controls.AddRange(new Control[] { hello, del, dark, status, notes, list, top });
        Shown += (s, e) => notes.Focus();
    }

    [STAThread]
    public static void Main()
    {
        Application.EnableVisualStyles();
        Application.Run(new JarvisTestWindow());
    }
}
