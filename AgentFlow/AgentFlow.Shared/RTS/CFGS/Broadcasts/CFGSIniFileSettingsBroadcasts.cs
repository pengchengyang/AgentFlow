// -----------------------------------------------------------------------
// <copyright company="Rolling Wireless SARL" file="CFGSIniFileSettingsBroadcasts.cs">
//     Copyright (c) Rolling Wireless SARL. All rights reserved.
// </copyright>
// -----------------------------------------------------------------------

namespace AgentFlow.Shared.RTS.CFGS.Broadcasts;

/// <summary>Shared topics for the CFGS Settings page and the AgentFlow Ini File Converter node.</summary>
public static class CFGSIniFileSettingsBroadcasts
{
    /// <summary>
    /// CFGS settings broadcast. The CFGS workflow's Ini File Converter node publishes its
    /// settings here (configure the node's BroadcastTopic parameter with this value); the
    /// CFGS GUI subscribes to it. Separate from the CFG topic so the two GUIs never receive
    /// each other's settings.
    /// </summary>
    public const string CFGSIniFileSettings =
        "Ini.File.Settings.CFGS.4E7A19C3-6B52-4D08-9FA1-C38D05E27B64";

    /// <summary>Save request published by the CFGS Settings page for the node to write the RWI.</summary>
    public const string CFGSIniFileSettingsSave =
        "Ini.File.Settings.Save.CFGS.A91D4B07-2F83-4C56-8E9B-D64018A7C532";
}
